"""Unit tests for per-GPU wattage cap control, persistence, hostctl/API, and power-cap benchmarking."""

from __future__ import annotations

import http.server
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from smoothllm.gpu_power import (
    GpuPowerSampler,
    apply_gpu_power_caps,
    parse_gpu_cap_specs,
    probe_gpu_power_caps,
    resolve_gpu_cap_targets,
    restore_gpu_power_caps,
)
from smoothllm.hostctl import HostCtlConfig, HostCtlDispatcher
from smoothllm.power import PowerConfig, execute_suspend_with_hooks, save_power_config
from smoothllm.power_bench import (
    parse_cap_profile,
    render_power_sweep_markdown,
    run_power_cap_sweep,
)
from smoothllm.power_cli import main as power_cli_main


def _create_amd_gpu(
    root: Path,
    *,
    bdf: str,
    card: str,
    kfd_node: int,
    gfx_target_version: int,
    device_id: str,
    cap_w: int,
    default_w: int,
    min_w: int = 100,
    max_w: int | None = None,
    draw_w: float = 42.5,
    temp_c: float = 55.0,
) -> Path:
    """Create a realistic synthetic AMD PCI + DRM + KFD + hwmon sysfs tree."""
    pci_dev = root / "sys/bus/pci/devices" / bdf
    hwmon = pci_dev / "hwmon/hwmon0"
    hwmon.mkdir(parents=True, exist_ok=True)
    (pci_dev / "class").write_text("0x030000\n", encoding="utf-8")
    (pci_dev / "vendor").write_text("0x1002\n", encoding="utf-8")
    (pci_dev / "device").write_text(f"{device_id}\n", encoding="utf-8")
    (pci_dev / "mem_info_vram_total").write_text(str(24 * 1024**3) + "\n", encoding="utf-8")
    (pci_dev / "mem_info_vram_used").write_text(str(1 * 1024**3) + "\n", encoding="utf-8")

    (hwmon / "power1_cap").write_text(f"{cap_w * 1_000_000}\n", encoding="utf-8")
    (hwmon / "power1_cap_default").write_text(f"{default_w * 1_000_000}\n", encoding="utf-8")
    (hwmon / "power1_cap_min").write_text(f"{min_w * 1_000_000}\n", encoding="utf-8")
    (hwmon / "power1_cap_max").write_text(f"{(max_w or default_w) * 1_000_000}\n", encoding="utf-8")
    (hwmon / "power1_average").write_text(f"{int(draw_w * 1_000_000)}\n", encoding="utf-8")
    (hwmon / "temp1_input").write_text(f"{int(temp_c * 1000)}\n", encoding="utf-8")

    # DRM card symlink pointing to PCI device
    drm_card = root / "sys/class/drm" / card
    drm_card.mkdir(parents=True, exist_ok=True)
    dev_link = drm_card / "device"
    if not dev_link.exists():
        os.symlink(pci_dev, dev_link)

    # KFD topology node mapping BDF -> gfx target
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
    return hwmon / "power1_cap"


def _create_heterogeneous_amd_rig(root: Path) -> dict[str, Path]:
    """Build a 2x RX 7900 XTX (gfx1100) + 1x MI50 (gfx906) + 1x read-only Intel iGPU tree."""
    cap_xtx0 = _create_amd_gpu(
        root,
        bdf="0000:03:00.0",
        card="card0",
        kfd_node=1,
        gfx_target_version=110000,
        device_id="0x744c",
        cap_w=355,
        default_w=355,
        min_w=100,
        max_w=355,
        draw_w=310.0,
        temp_c=74.0,
    )
    cap_xtx1 = _create_amd_gpu(
        root,
        bdf="0000:07:00.0",
        card="card1",
        kfd_node=2,
        gfx_target_version=110000,
        device_id="0x744c",
        cap_w=355,
        default_w=355,
        min_w=100,
        max_w=355,
        draw_w=305.0,
        temp_c=72.0,
    )
    cap_mi50 = _create_amd_gpu(
        root,
        bdf="0000:0b:00.0",
        card="card2",
        kfd_node=3,
        gfx_target_version=90006,
        device_id="0x66a1",
        cap_w=300,
        default_w=300,
        min_w=100,
        max_w=300,
        draw_w=240.0,
        temp_c=68.0,
    )
    # Read-only Intel iGPU (no writable power1_cap)
    igpu = root / "sys/bus/pci/devices/0000:00:02.0"
    igpu_hwmon = igpu / "hwmon/hwmon0"
    igpu_hwmon.mkdir(parents=True, exist_ok=True)
    (igpu / "class").write_text("0x030000\n", encoding="utf-8")
    (igpu / "vendor").write_text("0x8086\n", encoding="utf-8")
    (igpu / "device").write_text("0xa780\n", encoding="utf-8")
    ro_cap = igpu_hwmon / "power1_cap"
    ro_cap.write_text("65000000\n", encoding="utf-8")
    os.chmod(ro_cap, 0o444)

    return {
        "xtx0": cap_xtx0,
        "xtx1": cap_xtx1,
        "mi50": cap_mi50,
    }


class TestGpuPowerCaps(unittest.TestCase):
    def test_probe_and_heterogeneous_selector_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_heterogeneous_amd_rig(root)
            devices = probe_gpu_power_caps(root=root)
            self.assertEqual(len(devices), 4)

            by_bdf = {d["device_id"]: d for d in devices}
            self.assertTrue(by_bdf["0000:03:00.0"]["supported"])
            self.assertEqual(by_bdf["0000:03:00.0"]["arch"], "gfx1100")
            self.assertEqual(by_bdf["0000:03:00.0"]["current_cap_w"], 355.0)
            self.assertEqual(by_bdf["0000:0b:00.0"]["arch"], "gfx906")
            self.assertEqual(by_bdf["0000:0b:00.0"]["current_cap_w"], 300.0)
            self.assertFalse(by_bdf["0000:00:02.0"]["supported"])
            self.assertEqual(by_bdf["0000:00:02.0"]["control_method"], "read_only")

            specs = parse_gpu_cap_specs(["gfx1100=210", "gfx906=170"])
            resolved = resolve_gpu_cap_targets(specs, devices)
            self.assertEqual(
                resolved,
                {
                    "0000:03:00.0": 210.0,
                    "0000:07:00.0": 210.0,
                    "0000:0b:00.0": 170.0,
                },
            )

            # Precedence: all < arch < card < PCI BDF
            prec = resolve_gpu_cap_targets(
                {"all": 200.0, "gfx906": 170.0, "0000:03:00.0": 225.0},
                devices,
            )
            self.assertEqual(
                prec,
                {
                    "0000:03:00.0": 225.0,
                    "0000:07:00.0": 200.0,
                    "0000:0b:00.0": 170.0,
                },
            )

    def test_apply_bounds_validation_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            caps_paths = _create_heterogeneous_amd_rig(root)
            state_path = root / "run/smoothllm/gpu-power-cap-state.json"

            # Reject exceeding hardware max (anti-overclock guardrail)
            with self.assertRaises(ValueError) as ctx:
                apply_gpu_power_caps({"gfx1100": 400.0}, root=root, state_path=state_path)
            self.assertIn("exceeds hardware maximum", str(ctx.exception))

            # Reject below hardware min
            with self.assertRaises(ValueError) as ctx2:
                apply_gpu_power_caps({"gfx906": 50.0}, root=root, state_path=state_path)
            self.assertIn("below hardware minimum", str(ctx2.exception))

            # Apply 7900XTX=210W and MI50=170W
            res = apply_gpu_power_caps(
                {"gfx1100": 210.0, "gfx906": 170.0},
                root=root,
                state_path=state_path,
            )
            self.assertTrue(res["ok"], msg=res)
            self.assertEqual(caps_paths["xtx0"].read_text(encoding="utf-8").strip(), "210000000")
            self.assertEqual(caps_paths["xtx1"].read_text(encoding="utf-8").strip(), "210000000")
            self.assertEqual(caps_paths["mi50"].read_text(encoding="utf-8").strip(), "170000000")
            self.assertTrue(state_path.is_file())

            # Restore reverts to original 355W / 300W and cleans up state file
            rest = restore_gpu_power_caps(root=root, state_path=state_path)
            self.assertTrue(rest["ok"], msg=rest)
            self.assertEqual(caps_paths["xtx0"].read_text(encoding="utf-8").strip(), "355000000")
            self.assertEqual(caps_paths["xtx1"].read_text(encoding="utf-8").strip(), "355000000")
            self.assertEqual(caps_paths["mi50"].read_text(encoding="utf-8").strip(), "300000000")
            self.assertFalse(state_path.exists())

    def test_partial_multi_gpu_write_failure_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            caps_paths = _create_heterogeneous_amd_rig(root)
            state_path = root / "run/smoothllm/gpu-power-cap-state.json"

            real_write = Path.write_text

            def flaky_write(self_path: Path, data: str, *args: object, **kwargs: object) -> int:
                if self_path == caps_paths["xtx1"]:
                    raise OSError("simulated sysfs EIO on second GPU")
                return real_write(self_path, data, *args, **kwargs)

            with mock.patch.object(Path, "write_text", flaky_write):
                res = apply_gpu_power_caps({"gfx1100": 210.0}, root=root, state_path=state_path)

            self.assertFalse(res["ok"])
            self.assertTrue(res["rolled_back"])
            # First GPU must be rolled back to 355W
            self.assertEqual(caps_paths["xtx0"].read_text(encoding="utf-8").strip(), "355000000")

    def test_nvidia_power_cap_probe_set_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nv = root / "sys/bus/pci/devices/0000:01:00.0"
            nv.mkdir(parents=True)
            (nv / "class").write_text("0x030000\n", encoding="utf-8")
            (nv / "vendor").write_text("0x10de\n", encoding="utf-8")
            (nv / "device").write_text("0x2c02\n", encoding="utf-8")

            nv_state = {"limit": 360.0}

            def fake_runner(args: list[str], _timeout: float) -> tuple[int, str, str]:
                if "--query-gpu=pci.bus_id,name" in " ".join(args):
                    return (
                        0,
                        f"00000000:01:00.0, NVIDIA GeForce RTX 5080, 120.5, {nv_state['limit']:.2f}, 360.00, 150.00, 360.00",
                        "",
                    )
                if "-pl" in args:
                    idx = args.index("-pl")
                    nv_state["limit"] = float(args[idx + 1])
                    return 0, "Power limit set", ""
                return 1, "", "unexpected command"

            state_path = root / "run/smoothllm/gpu-power-cap-state.json"
            res = apply_gpu_power_caps(
                {"0000:01:00.0": 250.0},
                root=root,
                state_path=state_path,
                cmd_runner=fake_runner,
            )
            self.assertTrue(res["ok"], msg=res)
            self.assertEqual(nv_state["limit"], 250.0)

            rest = restore_gpu_power_caps(root=root, state_path=state_path, cmd_runner=fake_runner)
            self.assertTrue(rest["ok"], msg=rest)
            self.assertEqual(nv_state["limit"], 360.0)

    def test_power_config_persists_caps_and_reapplies_on_s3_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            caps_paths = _create_heterogeneous_amd_rig(root)
            cfg_path = root / "etc/smoothllm/power.json"

            cfg = PowerConfig(
                gpu_power_caps_w={"gfx1100": 210.0, "gfx906": 170.0},
                stop_services_before_sleep=[],
                pre_sleep_settle_s=0.0,
                post_resume_settle_s=0.0,
                drain_timeout_s=0.0,
                sleep_command=["true"],
            )
            save_power_config(cfg, path=cfg_path)
            loaded = PowerConfig.from_file(cfg_path)
            self.assertEqual(loaded.gpu_power_caps_w, {"gfx1100": 210.0, "gfx906": 170.0})

            with (
                mock.patch("smoothllm.power._run_cmd", return_value=(0, "", "")),
                mock.patch("smoothllm.power.enable_wol", return_value={"actions": []}),
                mock.patch("smoothllm.power.apply_amd_dpm_compute", return_value=[]),
            ):
                res = execute_suspend_with_hooks(loaded, dry_run=False, root=root)

            self.assertTrue(res["gpu_power_caps_applied"]["ok"])
            self.assertEqual(caps_paths["xtx0"].read_text(encoding="utf-8").strip(), "210000000")
            self.assertEqual(caps_paths["mi50"].read_text(encoding="utf-8").strip(), "170000000")
            self.assertIn("gpu_power_caps_s", res["resume_timings_s"])

    def test_hostctl_gpu_power_cap_action(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            caps_paths = _create_heterogeneous_amd_rig(root)
            svc = HostCtlDispatcher(HostCtlConfig(system_root=root))

            res_set = svc.dispatch(
                {"action": "gpu_power_cap", "subaction": "set", "caps": {"gfx1100": 210}, "dry_run": False}
            )
            self.assertTrue(res_set["ok"], msg=res_set)
            self.assertEqual(caps_paths["xtx0"].read_text(encoding="utf-8").strip(), "210000000")

            res_restore = svc.dispatch(
                {"action": "gpu_power_cap", "subaction": "restore", "dry_run": False}
            )
            self.assertTrue(res_restore["ok"], msg=res_restore)
            self.assertEqual(caps_paths["xtx0"].read_text(encoding="utf-8").strip(), "355000000")

    def test_power_sweep_llama_bench_and_markdown_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            caps_paths = _create_heterogeneous_amd_rig(root)

            # Create a dummy model file and fake llama-bench script whose speed reflects active cap
            model_file = root / "test-model.gguf"
            model_file.write_bytes(b"GGUF-FAKE-MODEL-CONTENT")

            fake_bench = root / "fake-llama-bench"
            fake_bench.write_text(
                "#!/usr/bin/env python3\n"
                "import json, pathlib, time\n"
                f"cap_uw = int(pathlib.Path({str(caps_paths['xtx0'])!r}).read_text().strip())\n"
                "cap_w = cap_uw / 1_000_000.0\n"
                "# Simulate realistic power-vs-speed curve: 210W keeps ~95% speed at ~60% power\n"
                "scale = 1.0 if cap_w >= 350 else 0.95\n"
                f"pathlib.Path({str(caps_paths['xtx0'].parent / 'power1_average')!r}).write_text(f'{{int(cap_w * 0.95 * 1_000_000)}}\\n')\n"
                f"pathlib.Path({str(caps_paths['xtx1'].parent / 'power1_average')!r}).write_text(f'{{int(cap_w * 0.95 * 1_000_000)}}\\n')\n"
                "time.sleep(0.12)\n"
                "rows = [\n"
                "  {'n_prompt': 512, 'n_gen': 0, 'avg_ts': round(1800.0 * scale, 2), 'stddev_ts': 5.0, 'samples_ts': [round(1800.0 * scale, 2)]},\n"
                "  {'n_prompt': 0, 'n_gen': 128, 'avg_ts': round(70.0 * scale, 2), 'stddev_ts': 0.2, 'samples_ts': [round(70.0 * scale, 2)]},\n"
                "]\n"
                "print(json.dumps(rows))\n",
                encoding="utf-8",
            )
            os.chmod(fake_bench, 0o755)

            sweep = run_power_cap_sweep(
                cap_specs=["stock", "gfx1100=210,gfx906=170"],
                mode="llama_bench",
                model_path=model_file,
                llama_bench=str(fake_bench),
                repeats=2,
                settle_s=0.0,
                sample_interval_s=0.02,
                root=root,
                state_path=root / "run/smoothllm/gpu-power-cap-state.json",
            )

            self.assertEqual(len(sweep["comparisons"]), 2)
            base_row, cap_row = sweep["comparisons"]
            self.assertEqual(base_row["label"], "stock")
            self.assertTrue(base_row["is_baseline"])
            self.assertEqual(cap_row["label"], "gfx1100=210,gfx906=170")
            self.assertEqual(cap_row["active_caps_w"]["0000:03:00.0"], 210.0)
            self.assertEqual(cap_row["active_caps_w"]["0000:0b:00.0"], 170.0)
            # Capped run should be slightly slower in tok/s but much higher in tok/J
            self.assertLess(cap_row["throughput_delta_pct"], 0.0)
            self.assertLess(cap_row["power_delta_pct"], 0.0)
            self.assertGreater(cap_row["efficiency_delta_pct"], 0.0)

            # Initial caps must be restored after sweep
            self.assertEqual(caps_paths["xtx0"].read_text(encoding="utf-8").strip(), "355000000")
            self.assertEqual(caps_paths["mi50"].read_text(encoding="utf-8").strip(), "300000000")

            md = render_power_sweep_markdown(sweep)
            self.assertIn("| `stock` |", md)
            self.assertIn("| `gfx1100=210,gfx906=170` |", md)
            self.assertIn("Efficiency (tok/J)", md)

    def test_power_sweep_managed_live_server(self) -> None:
        class _MockHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                body = json.dumps(
                    {
                        "choices": [{"message": {"content": "ok " * 16}}],
                        "usage": {"prompt_tokens": 32, "completion_tokens": 16},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                caps_paths = _create_heterogeneous_amd_rig(root)
                sweep = run_power_cap_sweep(
                    cap_specs=["stock", "eco:gfx1100=210,gfx906=170"],
                    mode="managed",
                    endpoint_url=f"http://127.0.0.1:{server.server_port}/v1",
                    model_alias="qwen4",
                    engine="radiance",
                    repeats=1,
                    concurrency_override=1,
                    max_tokens_override=16,
                    settle_s=0.0,
                    sample_interval_s=0.05,
                    root=root,
                    state_path=root / "run/smoothllm/gpu-power-cap-state.json",
                )
                self.assertEqual(len(sweep["comparisons"]), 2)
                self.assertEqual(sweep["comparisons"][1]["label"], "eco")
                self.assertEqual(sweep["comparisons"][1]["active_caps_w"]["0000:03:00.0"], 210.0)
                self.assertEqual(sweep["comparisons"][1]["active_caps_w"]["0000:0b:00.0"], 170.0)
                self.assertIsNotNone(sweep["comparisons"][1]["tok_per_joule"])
                # Restored to initial caps
                self.assertEqual(caps_paths["xtx0"].read_text(encoding="utf-8").strip(), "355000000")
        finally:
            server.shutdown()
            server.server_close()

    def test_parse_cap_profile_variants(self) -> None:
        self.assertEqual(parse_cap_profile("stock"), {"label": "stock", "mode": "default", "caps": {}})
        self.assertEqual(parse_cap_profile("current"), {"label": "current", "mode": "current", "caps": {}})
        self.assertEqual(
            parse_cap_profile("0000:03:00.0=210"),
            {"label": "0000:03:00.0=210", "mode": "set", "caps": {"0000:03:00.0": 210.0}},
        )
        self.assertEqual(
            parse_cap_profile("eco:gfx1100=210,gfx906=170"),
            {"label": "eco", "mode": "set", "caps": {"gfx1100": 210.0, "gfx906": 170.0}},
        )

    def test_power_cli_gpu_cap_status_and_set_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_heterogeneous_amd_rig(root)
            devices = probe_gpu_power_caps(root=root)
            with (
                mock.patch("smoothllm.power_cli.probe_gpu_power_caps", return_value=devices),
                mock.patch(
                    "smoothllm.power_cli.apply_gpu_power_caps",
                    side_effect=lambda caps, **kw: apply_gpu_power_caps(caps, root=root, **kw),
                ),
            ):
                rc_status = power_cli_main(["gpu-cap", "status", "--json", "--config", str(root / "power.json")])
                self.assertEqual(rc_status, 0)
                rc_set = power_cli_main(
                    ["gpu-cap", "set", "gfx1100=210", "gfx906=170", "--dry-run"]
                )
                self.assertEqual(rc_set, 0)


if __name__ == "__main__":
    unittest.main()
