"""Unit tests for Wake-on-LAN inspection, idle detection, and sleep state machine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smoothllm.power import (
    IdleSleepTracker,
    PowerConfig,
    count_active_tcp_connections,
    evaluate_sleep_eligibility,
    parse_ethtool_wol,
    parse_proc_net_tcp_established,
    probe_gpu_busy_percent,
    probe_nvidia_suspend_ready,
)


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


if __name__ == "__main__":
    unittest.main()
