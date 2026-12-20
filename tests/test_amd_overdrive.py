"""Unit tests for AMD OverDrive SCLK ceiling, undervolt, persistence, and CLI."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from smoothllm.gpu_power import (
    apply_amd_overdrive_caps,
    parse_amd_pp_od_clk_voltage,
    probe_amd_overdrive,
    restore_amd_overdrive_caps,
)
from smoothllm.power import (
    PowerConfig,
    apply_persisted_gpu_settings,
    execute_suspend_with_hooks,
    save_power_config,
)
from smoothllm.power_cli import main as power_cli_main


def _render_od_table(
    *,
    min_sclk: int = 500,
    max_sclk: int = 3010,
    vo_mv: int | None = 0,
    sclk_lo: int = 500,
    sclk_hi: int = 5000,
    vo_lo: int | None = -450,
    vo_hi: int | None = 0,
) -> str:
    lines = [
        "OD_SCLK:",
        f"0: {min_sclk}Mhz",
        f"1: {max_sclk}Mhz",
        "OD_MCLK:",
        "0: 97Mhz",
        "1: 1249Mhz",
    ]
    if vo_mv is not None:
        lines.extend(["OD_VDDGFX_OFFSET:", f"{vo_mv}mV"])
    lines.extend(
        [
            "OD_RANGE:",
            f"SCLK:     {sclk_lo}Mhz       {sclk_hi}Mhz",
            "MCLK:      97Mhz       1500Mhz",
        ]
    )
    if vo_lo is not None and vo_hi is not None:
        lines.append(f"VDDGFX_OFFSET:   {vo_lo}mV          {vo_hi}mV")
    return "\n".join(lines) + "\n"


def _create_amd_od_gpu(
    root: Path,
    *,
    bdf: str,
    card: str,
    kfd_node: int,
    gfx_target_version: int = 110000,
    device_id: str = "0x744c",
    max_sclk: int = 3010,
    vo_mv: int | None = 0,
    writable: bool = True,
    with_od_file: bool = True,
) -> Path | None:
    pci_dev = root / "sys/bus/pci/devices" / bdf
    pci_dev.mkdir(parents=True, exist_ok=True)
    (pci_dev / "class").write_text("0x030000\n", encoding="utf-8")
    (pci_dev / "vendor").write_text("0x1002\n", encoding="utf-8")
    (pci_dev / "device").write_text(f"{device_id}\n", encoding="utf-8")
    (pci_dev / "mem_info_vram_total").write_text(str(24 * 1024**3) + "\n", encoding="utf-8")
    (pci_dev / "mem_info_vram_used").write_text(str(1 * 1024**3) + "\n", encoding="utf-8")

    od_file: Path | None = None
    if with_od_file:
        od_file = pci_dev / "pp_od_clk_voltage"
        od_file.write_text(
            _render_od_table(
                max_sclk=max_sclk,
                vo_mv=vo_mv,
                vo_lo=-450 if vo_mv is not None else None,
                vo_hi=0 if vo_mv is not None else None,
            ),
            encoding="utf-8",
        )
        os.chmod(od_file, 0o644 if writable else 0o444)

    drm_card = root / "sys/class/drm" / card
    drm_card.mkdir(parents=True, exist_ok=True)
    dev_link = drm_card / "device"
    if not dev_link.exists():
        os.symlink(pci_dev, dev_link)

    domain_s, bus_s, devfn_s = bdf.split(":")
    dev_s, fn_s = devfn_s.split(".")
    domain = int(domain_s, 16)
    location_id = (int(bus_s, 16) << 8) | (int(dev_s, 16) << 3) | int(fn_s, 16)
    node_dir = root / "sys/class/kfd/kfd/topology/nodes" / str(kfd_node)
    node_dir.mkdir(parents=True, exist_ok=True)
    (node_dir / "gpu_id").write_text(f"{1000 + kfd_node}\n", encoding="utf-8")
    (node_dir / "properties").write_text(
        f"domain {domain}\nlocation_id {location_id}\ngfx_target_version {gfx_target_version}\n",
        encoding="utf-8",
    )
    return od_file


class _FakeOdSysfs:
    """Simulates amdgpu pp_od_clk_voltage command commits and resets on regular files."""

    def __init__(self, stock_max_sclk: int = 3010, fail_on_path: Path | None = None) -> None:
        self.stock_max_sclk = stock_max_sclk
        self.fail_on_path = fail_on_path
        self.history: list[tuple[Path, list[str]]] = []

    def __call__(self, od_path: Path, commands: list[str]) -> None:
        self.history.append((od_path, list(commands)))
        if self.fail_on_path is not None and od_path == self.fail_on_path:
            raise OSError("simulated sysfs write failure")
        parsed = parse_amd_pp_od_clk_voltage(od_path.read_text(encoding="utf-8"))
        cur_sclk = parsed["current_max_sclk_mhz"] or self.stock_max_sclk
        cur_vo = parsed["current_voltage_offset_mv"]
        for cmd in commands:
            parts = cmd.strip().split()
            if not parts:
                continue
            if parts[0] == "s" and len(parts) == 3:
                cur_sclk = int(parts[2])
            elif parts[0] == "vo" and len(parts) == 2:
                cur_vo = int(parts[1])
            elif parts[0] == "r":
                cur_sclk = self.stock_max_sclk
                if cur_vo is not None:
                    cur_vo = 0
        od_path.write_text(
            _render_od_table(
                max_sclk=cur_sclk,
                vo_mv=cur_vo,
                vo_lo=parsed["voltage_offset_min_mv"],
                vo_hi=parsed["voltage_offset_max_mv"],
            ),
            encoding="utf-8",
        )


class TestAmdOverdrive(unittest.TestCase):
    def test_parse_pp_od_clk_voltage_rdna3_and_legacy(self) -> None:
        parsed = parse_amd_pp_od_clk_voltage(_render_od_table(max_sclk=2500, vo_mv=-30))
        self.assertEqual(parsed["sclk_max_state_index"], 1)
        self.assertEqual(parsed["current_min_sclk_mhz"], 500)
        self.assertEqual(parsed["current_max_sclk_mhz"], 2500)
        self.assertEqual(parsed["current_voltage_offset_mv"], -30)
        self.assertEqual(parsed["sclk_range_min_mhz"], 500)
        self.assertEqual(parsed["sclk_range_max_mhz"], 5000)
        self.assertEqual(parsed["voltage_offset_min_mv"], -450)
        self.assertEqual(parsed["voltage_offset_max_mv"], 0)

        legacy = parse_amd_pp_od_clk_voltage(
            _render_od_table(max_sclk=1725, vo_mv=None, vo_lo=None, vo_hi=None)
        )
        self.assertEqual(legacy["current_max_sclk_mhz"], 1725)
        self.assertIsNone(legacy["current_voltage_offset_mv"])
        self.assertIsNone(legacy["voltage_offset_min_mv"])

    def test_probe_apply_reapply_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_amd_od_gpu(root, bdf="0000:03:00.0", card="card0", kfd_node=1)
            _create_amd_od_gpu(root, bdf="0000:23:00.0", card="card1", kfd_node=2)
            state_path = root / "run/smoothllm/gpu-od-state.json"
            fake_sysfs = _FakeOdSysfs(stock_max_sclk=3010)

            probed = probe_amd_overdrive(root=root)
            self.assertEqual(len(probed), 2)
            self.assertTrue(all(d["supported"] for d in probed))

            res = apply_amd_overdrive_caps(
                {"gfx1100": {"max_sclk_mhz": 2500, "voltage_offset_mv": -30}},
                root=root,
                state_path=state_path,
                od_writer=fake_sysfs,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["applied"]), 2)
            self.assertEqual(res["applied"][0]["verified_max_sclk_mhz"], 2500)
            self.assertEqual(res["applied"][0]["verified_voltage_offset_mv"], -30)
            self.assertTrue(state_path.is_file())

            # Moving down to 1900 then back up to 2400 is allowed (<= 3010 stock max)
            res2 = apply_amd_overdrive_caps(
                {"all": {"max_sclk_mhz": 1900, "voltage_offset_mv": -40}},
                root=root,
                state_path=state_path,
                od_writer=fake_sysfs,
            )
            self.assertTrue(res2["ok"])
            res3 = apply_amd_overdrive_caps(
                {"all": {"max_sclk_mhz": 2400, "voltage_offset_mv": -35}},
                root=root,
                state_path=state_path,
                od_writer=fake_sysfs,
            )
            self.assertTrue(res3["ok"])
            self.assertEqual(res3["applied"][0]["verified_max_sclk_mhz"], 2400)

            # Overclocking above stock max (3010) is rejected
            with self.assertRaisesRegex(ValueError, "exceeds stock max"):
                apply_amd_overdrive_caps(
                    {"all": {"max_sclk_mhz": 3100}},
                    root=root,
                    state_path=state_path,
                    od_writer=fake_sysfs,
                )

            # Positive voltage offset is rejected
            with self.assertRaisesRegex(ValueError, "overvolting is disallowed"):
                apply_amd_overdrive_caps(
                    {"all": {"voltage_offset_mv": 10}},
                    root=root,
                    state_path=state_path,
                    od_writer=fake_sysfs,
                )

            # Restore resets both GPUs to stock and removes state file
            rest = restore_amd_overdrive_caps(
                root=root,
                state_path=state_path,
                od_writer=fake_sysfs,
            )
            self.assertTrue(rest["ok"])
            self.assertEqual(len(rest["restored"]), 2)
            self.assertEqual(rest["restored"][0]["verified_max_sclk_mhz"], 3010)
            self.assertEqual(rest["restored"][0]["verified_voltage_offset_mv"], 0)
            self.assertFalse(state_path.exists())

    def test_multi_gpu_rollback_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            od0 = _create_amd_od_gpu(root, bdf="0000:03:00.0", card="card0", kfd_node=1)
            od1 = _create_amd_od_gpu(root, bdf="0000:23:00.0", card="card1", kfd_node=2)
            assert od0 is not None and od1 is not None
            fake_sysfs = _FakeOdSysfs(stock_max_sclk=3010, fail_on_path=od1)

            res = apply_amd_overdrive_caps(
                {"all": {"max_sclk_mhz": 2500, "voltage_offset_mv": -30}},
                root=root,
                state_path=root / "run/smoothllm/gpu-od-state.json",
                od_writer=fake_sysfs,
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res["rolled_back"])
            self.assertIn("0000:23:00.0", res["errors"])
            # GPU 0 was rolled back to stock (3010 MHz / 0 mV)
            parsed0 = parse_amd_pp_od_clk_voltage(od0.read_text(encoding="utf-8"))
            self.assertEqual(parsed0["current_max_sclk_mhz"], 3010)
            self.assertEqual(parsed0["current_voltage_offset_mv"], 0)

    def test_power_config_persistence_and_resume_reapply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "etc/smoothllm/power.json"
            cfg = PowerConfig(
                gpu_power_caps_w={"0000:03:00.0": 294.0},
                gpu_od_caps={"0000:03:00.0": {"max_sclk_mhz": 2500, "voltage_offset_mv": -30}},
            )
            save_power_config(cfg, path=cfg_path)
            loaded = PowerConfig.from_file(cfg_path)
            self.assertEqual(loaded.gpu_od_caps, {"0000:03:00.0": {"max_sclk_mhz": 2500, "voltage_offset_mv": -30}})

            with self.assertRaises(ValueError):
                PowerConfig.from_dict({"gpu_od_caps": {"0000:03:00.0": {"voltage_offset_mv": 25}}})

            with mock.patch("smoothllm.power.apply_gpu_power_caps", return_value={"ok": True}) as m_cap, \
                 mock.patch("smoothllm.power.apply_amd_overdrive_caps", return_value={"ok": True}) as m_od:
                boot_res = apply_persisted_gpu_settings(loaded, root=root)
                self.assertTrue(boot_res["gpu_power_caps_applied"]["ok"])
                self.assertTrue(boot_res["gpu_od_caps_applied"]["ok"])
                m_cap.assert_called_once()
                m_od.assert_called_once()

            with mock.patch("smoothllm.power._run_cmd", return_value=(3, "inactive", "")), \
                 mock.patch("smoothllm.power.subprocess.run") as m_sub, \
                 mock.patch("smoothllm.power.enable_wol"), \
                 mock.patch("smoothllm.power.apply_amd_dpm_compute", return_value=[]), \
                 mock.patch("smoothllm.power.apply_gpu_power_caps", return_value={"ok": True}) as m_cap, \
                 mock.patch("smoothllm.power.apply_amd_overdrive_caps", return_value={"ok": True}) as m_od:
                m_sub.return_value = mock.Mock(returncode=0)
                res = execute_suspend_with_hooks(loaded, dry_run=False, root=root)
                self.assertTrue(res["gpu_power_caps_applied"]["ok"])
                self.assertTrue(res["gpu_od_caps_applied"]["ok"])
                m_cap.assert_called_once()
                m_od.assert_called_once()

    def test_cli_gpu_clock_set_persist_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_amd_od_gpu(root, bdf="0000:03:00.0", card="card0", kfd_node=1)
            cfg_path = root / "power.json"
            state_path = root / "od-state.json"
            fake_sysfs = _FakeOdSysfs(stock_max_sclk=3010)

            orig_apply = apply_amd_overdrive_caps
            orig_restore = restore_amd_overdrive_caps
            orig_probe = probe_amd_overdrive

            def _apply_wrap(od_caps, **kwargs):
                kwargs["root"] = root
                kwargs["od_writer"] = fake_sysfs
                return orig_apply(od_caps, **kwargs)

            def _restore_wrap(**kwargs):
                kwargs["root"] = root
                kwargs["od_writer"] = fake_sysfs
                return orig_restore(**kwargs)

            def _probe_wrap(**kwargs):
                return orig_probe(root=root)

            with mock.patch("smoothllm.power_cli.apply_amd_overdrive_caps", side_effect=_apply_wrap), \
                 mock.patch("smoothllm.power_cli.restore_amd_overdrive_caps", side_effect=_restore_wrap), \
                 mock.patch("smoothllm.power_cli.probe_amd_overdrive", side_effect=_probe_wrap):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = power_cli_main([
                        "gpu-clock", "set", "gfx1100",
                        "--sclk-mhz", "2500",
                        "--voltage-offset-mv", "-30",
                        "--persist",
                        "--config", str(cfg_path),
                        "--state-file", str(state_path),
                    ])
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertTrue(out["ok"])
                cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    cfg_data["gpu_od_caps"],
                    {"0000:03:00.0": {"max_sclk_mhz": 2500, "voltage_offset_mv": -30}},
                )

                buf_st = io.StringIO()
                with redirect_stdout(buf_st):
                    rc_st = power_cli_main(["gpu-clock", "status", "--json", "--config", str(cfg_path)])
                self.assertEqual(rc_st, 0)
                st = json.loads(buf_st.getvalue())
                self.assertEqual(st["devices"][0]["current_max_sclk_mhz"], 2500)

                buf_rs = io.StringIO()
                with redirect_stdout(buf_rs):
                    rc_rs = power_cli_main([
                        "gpu-clock", "restore", "--persist",
                        "--config", str(cfg_path),
                        "--state-file", str(state_path),
                    ])
                self.assertEqual(rc_rs, 0)
                cfg_after = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(cfg_after["gpu_od_caps"], {})

    def test_cli_apply_persisted_noop_and_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "power.json"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = power_cli_main(["apply-persisted", "--config", str(cfg_path), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertIsNone(payload["gpu_power_caps_applied"])
            self.assertIsNone(payload["gpu_od_caps_applied"])

            save_power_config(
                PowerConfig(
                    gpu_power_caps_w={"0000:03:00.0": 294.0},
                    gpu_od_caps={"0000:03:00.0": {"max_sclk_mhz": 1900, "voltage_offset_mv": -40}},
                ),
                path=cfg_path,
            )
            with mock.patch(
                "smoothllm.power_cli.apply_persisted_gpu_settings",
                return_value={
                    "gpu_power_caps_applied": {"ok": True},
                    "gpu_od_caps_applied": {"ok": True},
                },
            ) as m_app:
                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = power_cli_main(["apply-persisted", "--config", str(cfg_path), "--json"])
                self.assertEqual(rc2, 0)
                m_app.assert_called_once()


if __name__ == "__main__":
    unittest.main()
