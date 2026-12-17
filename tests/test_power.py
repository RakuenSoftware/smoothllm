"""Unit tests for Wake-on-LAN inspection, idle detection, and sleep state machine."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smoothllm.power import (
    IdleSleepTracker,
    PowerConfig,
    apply_amd_dpm_compute,
    apply_amd_dpm_policy,
    count_active_tcp_connections,
    evaluate_sleep_eligibility,
    execute_suspend_with_hooks,
    inspect_sleep_daemon,
    parse_amd_active_power_profile,
    parse_ethtool_wol,
    parse_proc_net_tcp_established,
    pre_warm_page_cache,
    probe_gpu_busy_percent,
    probe_nvidia_suspend_ready,
    restore_amd_dpm_state,
    save_power_config,
    set_sleep_daemon,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPowerManagement(unittest.TestCase):
    def test_parse_ethtool_wol(self) -> None:
        sample = (
            "Settings for enp5s0:\n"
            "\tSupports Wake-on: pumbg\n"
            "\tWake-on: g\n"
            "\tLink detected: yes\n"
        )
        parsed = parse_ethtool_wol(sample)
        self.assertTrue(parsed["supports_magic_packet"])
        self.assertTrue(parsed["magic_packet_armed"])
        self.assertEqual(parsed["wol_mode"], "g")

        disabled = parse_ethtool_wol("Supports Wake-on: g\nWake-on: d\n")
        self.assertTrue(disabled["supports_magic_packet"])
        self.assertFalse(disabled["magic_packet_armed"])

    def test_parse_proc_net_tcp_established_matches_watched_ports(self) -> None:
        # 0x1F90 = 8080, 0x0016 = 22, state 01 = ESTABLISHED, 0A = LISTEN
        raw = (
            "  sl  local_address rem_address   st tx_queue rx_queue\n"
            "   0: 00000000:1F90 00000000:0000 0A 00000000:00000000\n"
            "   1: 0100A8C0:1F90 0200A8C0:C123 01 00000000:00000000\n"
            "   2: 0100A8C0:0016 0200A8C0:C456 01 00000000:00000000\n"
        )
        counts = parse_proc_net_tcp_established(raw, {22, 8080, 11434})
        self.assertEqual(counts, {8080: 1, 22: 1})

    def test_evaluate_sleep_eligibility_blocks_on_missing_wol_or_active_gpu_or_tcp(self) -> None:
        cfg = PowerConfig(
            idle_timeout_s=600,
            max_load_per_core=0.2,
            max_gpu_busy_percent=5,
            ignore_vram_residency=True,
            watched_tcp_ports=[8080],
            require_wol_armed=True,
        )
        idle_report = {
            "cpu": {"logical_cpus": 16},
            "load": {"load_1m": 0.2},
            "gpus": {"drm_devices": [{"card": "card0", "vram_total_bytes": 1000, "vram_used_bytes": 900}]},
        }
        power_ok = {
            "wol_ready": True,
            "sleep": {"suspend_supported": True, "sleep_inhibitors": []},
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "proc/net").mkdir(parents=True)
            (root / "sys/class/drm/card0/device").mkdir(parents=True)
            (root / "sys/class/drm/card0/device/gpu_busy_percent").write_text("0\n", encoding="utf-8")
            (root / "proc/net/tcp").write_text("sl local_address rem_address st\n", encoding="utf-8")

            # Clean idle host with WoL armed -> eligible!
            res = evaluate_sleep_eligibility(cfg, idle_report, power_ok, root=root)
            self.assertTrue(res["eligible"], msg=res)

            # Without WoL armed -> blocked by safety guardrail
            power_no_wol = {**power_ok, "wol_ready": False}
            res_no_wol = evaluate_sleep_eligibility(cfg, idle_report, power_no_wol, root=root)
            self.assertFalse(res_no_wol["eligible"])
            self.assertTrue(any("Wake-on-LAN" in b for b in res_no_wol["blockers"]))

            # Active GPU compute -> blocked
            (root / "sys/class/drm/card0/device/gpu_busy_percent").write_text("64\n", encoding="utf-8")
            self.assertEqual(probe_gpu_busy_percent(root=root), {"card0": 64})
            res_busy = evaluate_sleep_eligibility(cfg, idle_report, power_ok, root=root)
            self.assertFalse(res_busy["eligible"])
            self.assertTrue(any("compute busy" in b for b in res_busy["blockers"]))

            # Active TCP connection on port 8080 -> blocked
            (root / "sys/class/drm/card0/device/gpu_busy_percent").write_text("0\n", encoding="utf-8")
            (root / "proc/net/tcp").write_text(
                "sl local_address rem_address st\n0: 0100A8C0:1F90 0200A8C0:9999 01\n",
                encoding="utf-8",
            )
            self.assertEqual(count_active_tcp_connections([8080], root=root), {8080: 1})
            res_tcp = evaluate_sleep_eligibility(cfg, idle_report, power_ok, root=root)
            self.assertFalse(res_tcp["eligible"])
            self.assertTrue(any("port 8080" in b for b in res_tcp["blockers"]))

    def test_idle_sleep_tracker_requires_continuous_idle_and_resets_on_activity(self) -> None:
        tracker = IdleSleepTracker(idle_timeout_s=300)
        self.assertEqual(tracker.update(True, now=100.0), (False, 0.0))
        self.assertEqual(tracker.update(True, now=350.0), (False, 250.0))
        # Activity resets timer
        self.assertEqual(tracker.update(False, now=360.0), (False, 0.0))
        self.assertEqual(tracker.update(True, now=400.0), (False, 0.0))
        self.assertEqual(tracker.update(True, now=700.0), (True, 300.0))

    def test_probe_nvidia_suspend_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(probe_nvidia_suspend_ready(root=root))
            (root / "proc/driver/nvidia").mkdir(parents=True)
            (root / "proc/driver/nvidia/params").write_text(
                "PreserveVideoMemoryAllocations: 1\n", encoding="utf-8"
            )
            self.assertTrue(probe_nvidia_suspend_ready(root=root))
            (root / "proc/driver/nvidia/params").write_text(
                "PreserveVideoMemoryAllocations: 0\n", encoding="utf-8"
            )
            self.assertFalse(probe_nvidia_suspend_ready(root=root))

    def test_power_config_roundtrip_and_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "power.json"
            cfg = PowerConfig(
                idle_timeout_s=600,
                poll_interval_s=15,
                stop_services_before_sleep=["radiance.service"],
            )
            dry = save_power_config(cfg, path=cfg_path, dry_run=True)
            self.assertTrue(dry["dry_run"])
            self.assertFalse(cfg_path.exists())

            saved = save_power_config(cfg, path=cfg_path, dry_run=False)
            self.assertFalse(saved["dry_run"])
            self.assertTrue(cfg_path.is_file())

            loaded = PowerConfig.from_file(cfg_path)
            self.assertEqual(loaded.idle_timeout_s, 600)
            self.assertEqual(loaded.stop_services_before_sleep, ["radiance.service"])
            self.assertEqual(loaded.to_dict()["stop_services_before_sleep"], ["radiance.service"])

            with self.assertRaises(ValueError):
                PowerConfig.from_dict({"stop_services_before_sleep": ["bad;service"]})
            with self.assertRaises(ValueError):
                PowerConfig.from_dict({"pre_sleep_settle_s": -1.0})
            with self.assertRaises(ValueError):
                PowerConfig.from_dict({"post_resume_settle_s": -0.5})
            with self.assertRaises(ValueError):
                PowerConfig.from_dict({"pre_warm_paths": "not-a-list"})

    def test_apply_amd_dpm_compute_and_pre_warm_page_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev = root / "sys/class/drm/card0/device"
            dev.mkdir(parents=True)
            (dev / "vendor").write_text("0x1002\n", encoding="utf-8")
            (dev / "power_dpm_force_performance_level").write_text("auto\n", encoding="utf-8")
            (dev / "pp_power_profile_mode").write_text(
                "NUM NAME\n 0 BOOTUP_DEFAULT\n 5 COMPUTE\n", encoding="utf-8"
            )
            # Non-AMD card should be skipped
            dev1 = root / "sys/class/drm/card1/device"
            dev1.mkdir(parents=True)
            (dev1 / "vendor").write_text("0x10de\n", encoding="utf-8")

            applied = apply_amd_dpm_compute(root=root)
            self.assertEqual(applied, ["card0"])
            self.assertEqual((dev / "pp_power_profile_mode").read_text(encoding="utf-8").strip(), "5")
            self.assertEqual(
                (dev / "power_dpm_force_performance_level").read_text(encoding="utf-8").strip(),
                "auto",
            )

            model_dir = root / "models"
            model_dir.mkdir()
            m1 = model_dir / "weights.gguf"
            m1.write_bytes(b"0" * 4096)
            warmed = pre_warm_page_cache([str(model_dir), str(root / "nonexistent")])
            self.assertEqual(warmed, [str(m1)])

    def test_execute_suspend_with_hooks_stops_active_and_always_restarts(self) -> None:
        cfg = PowerConfig(
            sleep_command=["systemctl", "suspend"],
            stop_services_before_sleep=["radiance.service", "inactive.service"],
        )
        calls: list[list[str]] = []

        def fake_run_cmd(args: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
            calls.append(args)
            if args[:2] == ["systemctl", "is-active"]:
                return (0, "active", "") if args[2] == "radiance.service" else (3, "inactive", "")
            if args == ["tuned-adm", "active"]:
                return (0, "Current active profile: smoothllm-performance", "")
            return (0, "", "")

        with mock.patch("smoothllm.power._run_cmd", side_effect=fake_run_cmd), mock.patch(
            "smoothllm.power.enable_wol", return_value={"actions": []}
        ) as wol_mock, mock.patch(
            "smoothllm.power.apply_amd_dpm_compute", return_value=["card0", "card1"]
        ) as dpm_mock, mock.patch(
            "smoothllm.power.time.sleep"
        ) as sleep_mock, mock.patch(
            "smoothllm.power.subprocess.run", return_value=mock.Mock(returncode=0)
        ) as suspend_mock:
            res = execute_suspend_with_hooks(cfg, dry_run=False)

        self.assertEqual(res["stopped_services"], ["radiance.service"])
        self.assertEqual(res["restarted_services"], ["radiance.service"])
        self.assertEqual(res["amd_dpm_applied"], ["card0", "card1"])
        self.assertEqual(res["tuned_reapplied"], "smoothllm-performance")
        self.assertEqual(res["sleep_returncode"], 0)
        self.assertEqual(wol_mock.call_count, 2)
        dpm_mock.assert_called_once()
        # Pre-sleep settle (3.0s) and post-resume settle (<= 1.0s)
        self.assertEqual(sleep_mock.call_count, 2)
        self.assertEqual(sleep_mock.call_args_list[0], mock.call(3.0))
        self.assertGreater(sleep_mock.call_args_list[1].args[0], 0.0)
        self.assertLessEqual(sleep_mock.call_args_list[1].args[0], 1.0)
        suspend_mock.assert_called_once_with(["systemctl", "suspend"], check=False)
        self.assertIn(["systemctl", "stop", "radiance.service"], calls)
        self.assertIn(["sync"], calls)
        self.assertLess(
            calls.index(["systemctl", "stop", "radiance.service"]),
            calls.index(["sync"]),
        )
        # Critical-path optimization: start service with --no-block BEFORE tuned-adm reload
        self.assertIn(["systemctl", "start", "--no-block", "radiance.service"], calls)
        self.assertIn(["tuned-adm", "off"], calls)
        self.assertIn(["tuned-adm", "profile", "smoothllm-performance"], calls)
        self.assertLess(
            calls.index(["systemctl", "start", "--no-block", "radiance.service"]),
            calls.index(["tuned-adm", "off"]),
        )
        self.assertLess(
            calls.index(["tuned-adm", "off"]),
            calls.index(["tuned-adm", "profile", "smoothllm-performance"]),
        )
        for key in (
            "amd_dpm_s",
            "pre_warm_s",
            "settle_s",
            "service_start_s",
            "wol_rearm_s",
            "tuned_reapply_s",
            "total_post_resume_s",
        ):
            self.assertIn(key, res["resume_timings_s"])

        # Even if suspend raises, finally block must restart stopped services
        calls.clear()
        with mock.patch("smoothllm.power._run_cmd", side_effect=fake_run_cmd), mock.patch(
            "smoothllm.power.enable_wol", return_value={"actions": []}
        ), mock.patch(
            "smoothllm.power.apply_amd_dpm_compute", return_value=[]
        ), mock.patch(
            "smoothllm.power.time.sleep"
        ), mock.patch(
            "smoothllm.power.subprocess.run", side_effect=OSError("suspend error")
        ):
            with self.assertRaises(OSError):
                execute_suspend_with_hooks(cfg, dry_run=False)
        self.assertIn(["systemctl", "start", "--no-block", "radiance.service"], calls)

    def test_sleep_daemon_inspect_and_toggle_dry_run(self) -> None:
        with mock.patch("smoothllm.power._run_cmd", return_value=(0, "enabled", "")):
            st = inspect_sleep_daemon()
        self.assertTrue(st["enabled"])
        self.assertEqual(st["unit"], "smoothllm-sleepd.service")

        dry_on = set_sleep_daemon(True, dry_run=True)
        self.assertEqual(dry_on["command"], ["systemctl", "enable", "--now", "smoothllm-sleepd.service"])
        dry_off = set_sleep_daemon(False, dry_run=True)
        self.assertEqual(dry_off["command"], ["systemctl", "disable", "--now", "smoothllm-sleepd.service"])

    def test_packaged_power_json_and_wol_udev_rule(self) -> None:
        power_json = json.loads((REPO_ROOT / "packaging/power/power.json").read_text(encoding="utf-8"))
        stop_list = power_json["stop_services_before_sleep"]
        self.assertIn("radiance.service", stop_list)
        self.assertIn("aimee-native-radiance.service", stop_list)
        self.assertLess(
            stop_list.index("aimee-native-radiance.service"),
            stop_list.index("radiance.service"),
        )
        self.assertGreater(power_json["pre_sleep_settle_s"], 0.0)
        self.assertGreater(power_json["post_resume_settle_s"], 0.0)

        udev = (REPO_ROOT / "packaging/udev/71-smoothllm-wol.rules").read_text(encoding="utf-8")
        self.assertIn('ACTION=="add|move"', udev)
        self.assertIn('KERNEL=="en*|eth*|net*"', udev)

        watchdog = (REPO_ROOT / "packaging/sysctl/99-smoothllm-watchdog.conf").read_text(encoding="utf-8")
        self.assertIn("kernel.panic = 10", watchdog)
        self.assertIn("kernel.softlockup_panic = 1", watchdog)
        self.assertIn("kernel.hardlockup_panic = 1", watchdog)

        journald_sync = (REPO_ROOT / "packaging/systemd/10-smoothllm-sync.conf").read_text(encoding="utf-8")
        self.assertIn("SyncIntervalSec=15s", journald_sync)

    def test_amd_dpm_policy_save_restore_and_partial_failure_rollback(self) -> None:
        profile_table = (
            "NUM        MODE_NAME\n"
            "  0   BOOTUP_DEFAULT*:\n"
            "  5          COMPUTE :\n"
        )
        self.assertEqual(parse_amd_active_power_profile(profile_table), "0")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for card in ("card0", "card1"):
                dev = root / "sys/class/drm" / card / "device"
                dev.mkdir(parents=True)
                (dev / "vendor").write_text("0x1002\n", encoding="utf-8")
                (dev / "power_dpm_force_performance_level").write_text("auto\n", encoding="utf-8")
                (dev / "pp_power_profile_mode").write_text(profile_table, encoding="utf-8")

            state_file = root / "run/dpm-state.json"
            res = apply_amd_dpm_policy("layer_split_high", root=root, state_path=state_file)
            self.assertTrue(res["ok"])
            self.assertEqual(res["applied_cards"], ["card0", "card1"])
            self.assertTrue(state_file.is_file())
            self.assertEqual(
                (root / "sys/class/drm/card0/device/power_dpm_force_performance_level").read_text().strip(),
                "high",
            )
            self.assertEqual(
                (root / "sys/class/drm/card0/device/pp_power_profile_mode").read_text().strip(),
                "5",
            )

            restored = restore_amd_dpm_state(root=root, state_path=state_file)
            self.assertTrue(restored["ok"])
            self.assertEqual(restored["restored_cards"], ["card0", "card1"])
            self.assertFalse(state_file.exists())
            self.assertEqual(
                (root / "sys/class/drm/card0/device/power_dpm_force_performance_level").read_text().strip(),
                "auto",
            )
            self.assertEqual(
                (root / "sys/class/drm/card0/device/pp_power_profile_mode").read_text().strip(),
                "0",
            )

            # Simulate partial failure on card1: make card1's DPM file a directory so write_text raises OSError
            (root / "sys/class/drm/card0/device/pp_power_profile_mode").write_text(profile_table, encoding="utf-8")
            card1_dpm = root / "sys/class/drm/card1/device/power_dpm_force_performance_level"
            card1_dpm.unlink()
            card1_dpm.mkdir()

            fail_res = apply_amd_dpm_policy("layer_split_high", root=root)
            self.assertFalse(fail_res["ok"])
            self.assertTrue(fail_res["rolled_back"])
            self.assertIn("card1", fail_res["errors"])
            # card0 must have been rolled back to its original 'auto' and profile '0'
            self.assertEqual(
                (root / "sys/class/drm/card0/device/power_dpm_force_performance_level").read_text().strip(),
                "auto",
            )
            self.assertEqual(
                (root / "sys/class/drm/card0/device/pp_power_profile_mode").read_text().strip(),
                "0",
            )


    def test_execute_suspend_drains_and_gates_aimee_bridge_on_upstream_readiness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inhibit_path = root / "run/smoothllm/sleep-inhibit.json"
            inhibit_path.parent.mkdir(parents=True, exist_ok=True)
            inhibit_path.write_text(
                json.dumps(
                    {
                        "inhibited": False,
                        "watched_ports": [8081, 8181],
                        "stop_order_before_sleep": [
                            "smoothllm-aimee-native@dep1.service",
                            "smoothllm-deploy@dep1.service",
                            "smoothllm-deploy@dep2.service",
                        ],
                        "restore_order_on_wake": [
                            "smoothllm-deploy@dep1.service",
                            "smoothllm-aimee-native@dep1.service",
                        ],
                        "restore_dependencies": {
                            "smoothllm-aimee-native@dep1.service": {
                                "upstream_unit": "smoothllm-deploy@dep1.service",
                                "health_url": "http://127.0.0.1:8081/health",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )

            cfg = PowerConfig(
                sleep_command=["systemctl", "suspend"],
                stop_services_before_sleep=[],
                drain_timeout_s=2.0,
                bridge_ready_timeout_s=2.0,
                pre_sleep_settle_s=0.0,
                post_resume_settle_s=0.0,
            )
            calls: list[list[str]] = []

            def fake_run_cmd(args: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
                calls.append(args)
                if args[:2] == ["systemctl", "is-active"]:
                    return (0, "active", "")
                if args == ["tuned-adm", "active"]:
                    return (0, "Current active profile: smoothllm-performance", "")
                return (0, "", "")

            # First drain poll sees 1 active connection on port 8081; second poll sees drained
            conn_polls = iter([{8081: 1}, {}])
            # First health probe fails (engine warming up); second succeeds -> bridge starts
            probe_results = iter([False, True])

            with mock.patch("smoothllm.power._run_cmd", side_effect=fake_run_cmd), mock.patch(
                "smoothllm.power.count_active_tcp_connections",
                side_effect=lambda ports, root=Path("/"): next(conn_polls, {}),
            ), mock.patch(
                "smoothllm.power._probe_http_ready",
                side_effect=lambda url, timeout=1.5: next(probe_results, True),
            ), mock.patch(
                "smoothllm.power.enable_wol", return_value={"actions": []}
            ), mock.patch(
                "smoothllm.power.apply_amd_dpm_compute", return_value=["card0"]
            ), mock.patch(
                "smoothllm.power.time.sleep"
            ), mock.patch(
                "smoothllm.power.subprocess.run", return_value=mock.Mock(returncode=0)
            ):
                res = execute_suspend_with_hooks(cfg, dry_run=False, root=root)

            self.assertTrue(res["drain"]["drained"])
            # Bridge stopped BEFORE upstream engine
            self.assertEqual(
                res["stopped_services"],
                [
                    "smoothllm-aimee-native@dep1.service",
                    "smoothllm-deploy@dep1.service",
                    "smoothllm-deploy@dep2.service",
                ],
            )
            # Only dep1 (restore_on_wake) restored; dep2 stays stopped; engine starts BEFORE bridge
            self.assertEqual(
                res["restarted_services"],
                [
                    "smoothllm-deploy@dep1.service",
                    "smoothllm-aimee-native@dep1.service",
                ],
            )
            self.assertEqual(
                res["bridge_readiness"],
                {"smoothllm-aimee-native@dep1.service": True},
            )
            self.assertEqual(res["restart_errors"], {})
            self.assertLess(
                calls.index(["systemctl", "start", "--no-block", "smoothllm-deploy@dep1.service"]),
                calls.index(["systemctl", "start", "--no-block", "smoothllm-aimee-native@dep1.service"]),
            )


if __name__ == "__main__":
    unittest.main()
