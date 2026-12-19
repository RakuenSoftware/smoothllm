"""Tests for hardware-gated NVIDIA driver automation and Radiance CUDA adapter support."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from smoothllm.adapters import (
    DeploymentIntent,
    HostDevice,
    HostInventory,
    ModelRecord,
    RadianceAdapter,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_SCRIPT = REPO_ROOT / "scripts/setup-nvidia-drivers.sh"


def _run_check(simulate_pci: str, *, container: bool = False, extra: list[str] | None = None) -> tuple[int, dict[str, str], str]:
    cmd = ["bash", str(SETUP_SCRIPT), "--check", "--simulate-pci", simulate_pci]
    if container:
        cmd.append("--simulate-container")
    else:
        cmd.append("--simulate-bare-metal")
    if extra:
        cmd.extend(extra)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    kv: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    return proc.returncode, kv, proc.stderr


class TestNvidiaDriverAutoSetup(unittest.TestCase):
    def test_no_nvidia_hardware_is_clean_noop(self) -> None:
        rc, kv, _ = _run_check("none")
        self.assertEqual(rc, 0)
        self.assertEqual(kv["NVIDIA_DETECTED"], "false")
        self.assertEqual(kv["DRIVER_PROFILE"], "none")

        # Non-check execution with --simulate-pci none must also exit 0 cleanly without root
        proc = subprocess.run(
            ["bash", str(SETUP_SCRIPT), "--yes", "--simulate-pci", "none"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("No NVIDIA GPU detected", proc.stdout)

    def test_pascal_gpus_select_legacy_r580_proprietary_profile(self) -> None:
        # GP100 (Tesla P100), GP102 (GTX 1080 Ti), GP106 (GTX 1060), GP108 (GT 1030)
        for pci_id in ("0x15f8", "0x1b06", "0x1c03", "0x1d01"):
            rc, kv, err = _run_check(pci_id)
            self.assertEqual(rc, 0, msg=f"{pci_id}: {err}")
            self.assertEqual(kv["NVIDIA_DETECTED"], "true")
            self.assertEqual(kv["DRIVER_PROFILE"], "pascal-r580", msg=f"{pci_id}: {kv}")
            self.assertEqual(kv["GPU_FAMILIES"], "pascal")
            self.assertEqual(kv["APT_SOURCES_FILE"], "smoothllm-nvidia-cuda-pascal.sources")
            self.assertEqual(kv["APT_PINS_FILE"], "91-smoothllm-nvidia-pascal-pins.pref")
            self.assertIn("nvidia-driver-pinning-580", kv["KERNEL_DRIVER_PACKAGES"])
            self.assertIn("cuda-drivers-580", kv["KERNEL_DRIVER_PACKAGES"])
            self.assertEqual(kv["USERSPACE_PACKAGES"], "libcublas-12-9")

    def test_turing_ampere_ada_blackwell_select_modern_open_profile(self) -> None:
        # Turing RTX 2080 Ti (0x1e04), Ampere RTX 3090 (0x2204),
        # Ada RTX 4090 (0x2684), Blackwell RTX 5080 (0x2c02)
        cases = [
            ("0x1e04", "modern"),
            ("0x2204", "modern"),
            ("0x2684", "modern"),
            ("0x2c02", "blackwell"),
        ]
        for pci_id, expected_family in cases:
            rc, kv, err = _run_check(pci_id)
            self.assertEqual(rc, 0, msg=f"{pci_id}: {err}")
            self.assertEqual(kv["NVIDIA_DETECTED"], "true")
            self.assertEqual(kv["DRIVER_PROFILE"], "modern-open", msg=f"{pci_id}: {kv}")
            self.assertEqual(kv["GPU_FAMILIES"], expected_family)
            self.assertEqual(kv["APT_SOURCES_FILE"], "smoothllm-nvidia-cuda.sources")
            self.assertEqual(kv["APT_PINS_FILE"], "91-smoothllm-nvidia-pins.pref")
            self.assertIn("nvidia-kernel-open-dkms", kv["KERNEL_DRIVER_PACKAGES"])
            self.assertEqual(kv["USERSPACE_PACKAGES"], "libcublas-13-5")

    def test_volta_not_misclassified_as_pascal(self) -> None:
        # GV100 Tesla V100 (0x1db4) is Volta (sm_70), not Pascal, and also uses R580 proprietary
        rc, kv, err = _run_check("0x1db4")
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(kv["GPU_FAMILIES"], "volta")
        self.assertEqual(kv["DRIVER_PROFILE"], "volta-r580")

    def test_mixed_pascal_and_blackwell_refused(self) -> None:
        rc, kv, err = _run_check("0x1b06,0x2c02")
        self.assertEqual(rc, 2)
        self.assertEqual(kv["DRIVER_PROFILE"], "unsupported-mixed")
        self.assertIn("Incompatible mixed GPU topology", err)

    def test_container_mode_skips_kernel_driver_packages(self) -> None:
        rc_p, kv_p, _ = _run_check("0x1b06", container=True)
        self.assertEqual(rc_p, 0)
        self.assertEqual(kv_p["CONTAINER"], "true")
        self.assertEqual(kv_p["KERNEL_DRIVER_PACKAGES"], "none")
        self.assertEqual(kv_p["USERSPACE_PACKAGES"], "libcublas-12-9")

        rc_b, kv_b, _ = _run_check("0x2c02", container=True)
        self.assertEqual(rc_b, 0)
        self.assertEqual(kv_b["CONTAINER"], "true")
        self.assertEqual(kv_b["KERNEL_DRIVER_PACKAGES"], "none")
        self.assertEqual(kv_b["USERSPACE_PACKAGES"], "libcublas-13-5")

    def test_dry_run_emits_expected_apt_plan(self) -> None:
        proc_pascal = subprocess.run(
            ["bash", str(SETUP_SCRIPT), "--dry-run", "--yes", "--simulate-bare-metal", "--simulate-pci", "0x1b06"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("smoothllm-nvidia-cuda-pascal.sources", proc_pascal.stdout)
        self.assertIn("nvidia-driver-pinning-580", proc_pascal.stdout)
        self.assertIn("cuda-drivers-580", proc_pascal.stdout)
        self.assertIn("libcublas-12-9", proc_pascal.stdout)
        self.assertIn("smooth-radiance-cuda", proc_pascal.stdout)

        proc_bw = subprocess.run(
            ["bash", str(SETUP_SCRIPT), "--dry-run", "--yes", "--simulate-bare-metal", "--simulate-pci", "0x2c02"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("smoothllm-nvidia-cuda.sources", proc_bw.stdout)
        self.assertIn("nvidia-kernel-open-dkms", proc_bw.stdout)
        self.assertIn("libcublas-13-5", proc_bw.stdout)
        self.assertIn("smooth-radiance-cuda", proc_bw.stdout)

    def test_nvidia_apt_profiles_enforce_mutual_pin_guardrails(self) -> None:
        modern_pins = (REPO_ROOT / "packaging/apt/91-smoothllm-nvidia-pins.pref").read_text(encoding="utf-8")
        self.assertIn("Package: cuda cuda-drivers nvidia-kernel-dkms", modern_pins)
        self.assertIn("Pin-Priority: -1", modern_pins)
        self.assertIn("nvidia-kernel-open-dkms", modern_pins)

        pascal_pins = (REPO_ROOT / "packaging/apt/91-smoothllm-nvidia-pascal-pins.pref").read_text(encoding="utf-8")
        self.assertIn("Package: cuda cuda-drivers nvidia-open nvidia-kernel-open-dkms", pascal_pins)
        self.assertIn("Pin-Priority: -1", pascal_pins)
        self.assertIn("nvidia-driver-pinning-580", pascal_pins)
        self.assertIn("cuda-drivers-580", pascal_pins)
        self.assertIn("libcublas-12-9", pascal_pins)

        pascal_sources = (REPO_ROOT / "packaging/apt/smoothllm-nvidia-cuda-pascal.sources").read_text(encoding="utf-8")
        self.assertIn("repos/debian12/x86_64/", pascal_sources)
        self.assertIn("/usr/share/keyrings/cuda-archive-keyring.gpg", pascal_sources)


class TestRadianceCudaAdapter(unittest.TestCase):
    def test_radiance_cuda_blackwell_and_pascal_capabilities_and_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rad_bin = t / "opt/radiance/bin/radiance"
            rad_bin.parent.mkdir(parents=True, exist_ok=True)
            rad_bin.write_text("#!/bin/sh\necho smooth-radiance 2.10.1\n", encoding="utf-8")
            rad_bin.chmod(0o755)
            rad_home = t / "opt/radiance/share/radiance"
            (rad_home / "architectures").mkdir(parents=True, exist_ok=True)
            (rad_home / "kernels").mkdir(parents=True, exist_ok=True)
            (rad_home / "architectures/qwen3.so").write_bytes(b"so")
            (rad_home / "kernels/libcuda.so").write_bytes(b"so")
            (rad_home / "kernels/libgeneric.so").write_bytes(b"so")

            bw_host = HostInventory(
                devices=(
                    HostDevice("0000:01:00.0", "nvidia", "sm_120", "RTX 5080", 16 * 1024**3, 16 * 1024**3, compute_capability=(12, 0)),
                ),
                total_ram_bytes=64 * 1024**3,
                available_ram_bytes=56 * 1024**3,
            )
            adapter = RadianceAdapter(binary_path=rad_bin, lib_dir=t / "missing", deployments_etc_dir=t / "etc")
            install = adapter.probe_installation(bw_host)
            self.assertTrue(install.installed)
            self.assertIn("cuda", install.backends)
            self.assertTrue(install.details["cuda_plugin_installed"])

            caps = adapter.describe_capabilities(install, bw_host)
            cuda_entries = [e for e in caps.entries if e.backend == "cuda"]
            self.assertEqual(len(cuda_entries), 1)
            self.assertEqual(cuda_entries[0].device_arch, "sm_120")
            self.assertEqual(cuda_entries[0].qualification_tier, "software_verified")

            model = ModelRecord(
                id="qwen3-8b",
                name="Qwen3 8B",
                format="rad",
                local_path=str(t / "qwen3.rad"),
                size_bytes=8 * 1024**3,
                metadata={"quantization": "q8_0"},
            )
            compat = adapter.inspect_model(model, install, bw_host)
            self.assertEqual(compat.required_packages, ())

            intent = DeploymentIntent(
                deployment_id="dep-rtx5080",
                alias="qwen3",
                engine_id="radiance",
                model_id=model.id,
                device_pool=("0000:01:00.0",),
            )
            plan = adapter.estimate_resources(intent, model, bw_host)
            spec = adapter.validate_and_render(intent, model, plan, install, bw_host)
            self.assertTrue(spec.valid, msg=str(spec.issues))
            self.assertNotIn("ROCM_PATH", spec.env)
            self.assertNotIn("LD_LIBRARY_PATH", spec.env)

            # Missing Radiance install on NVIDIA host requests smooth-radiance-cuda
            missing_adapter = RadianceAdapter(
                binary_path=t / "nonexistent/radiance",
                lib_dir=t / "missing",
                deployments_etc_dir=t / "etc",
            )
            missing_install = missing_adapter.probe_installation(bw_host)
            missing_compat = missing_adapter.inspect_model(model, missing_install, bw_host)
            self.assertIn("smooth-radiance-cuda", missing_compat.required_packages)

            # Pascal sm_61 host is accepted and notes legacy R580 proprietary requirement
            pascal_host = HostInventory(
                devices=(
                    HostDevice("0000:02:00.0", "nvidia", "sm_61", "GTX 1080 Ti", 11 * 1024**3, 11 * 1024**3, compute_capability=(6, 1)),
                ),
            )
            pascal_caps = adapter.describe_capabilities(install, pascal_host)
            p_entries = [e for e in pascal_caps.entries if e.backend == "cuda"]
            self.assertEqual(len(p_entries), 1)
            self.assertEqual(p_entries[0].device_arch, "sm_61")
            self.assertIn("R580", p_entries[0].notes)

            # Pre-Pascal sm_52 (Maxwell) is rejected cleanly
            maxwell_host = HostInventory(
                devices=(
                    HostDevice("0000:03:00.0", "nvidia", "sm_52", "GTX 980 Ti", 6 * 1024**3, 6 * 1024**3, compute_capability=(5, 2)),
                ),
            )
            maxwell_intent = DeploymentIntent(
                deployment_id="dep-maxwell",
                alias="qwen3",
                engine_id="radiance",
                model_id=model.id,
                device_pool=("0000:03:00.0",),
            )
            maxwell_plan = adapter.estimate_resources(maxwell_intent, model, maxwell_host)
            maxwell_spec = adapter.validate_and_render(maxwell_intent, model, maxwell_plan, install, maxwell_host)
            self.assertFalse(maxwell_spec.valid)
            self.assertIn("radiance_cuda_min_sm60", {i.code for i in maxwell_spec.issues})


if __name__ == "__main__":
    unittest.main()
