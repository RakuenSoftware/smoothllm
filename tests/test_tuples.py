"""Unit tests for qualified tuple verification and Debian version comparison."""

from __future__ import annotations

import unittest
from pathlib import Path

from smoothllm.tuples import (
    compare_deb_versions,
    load_tuple,
    render_apt_preferences,
    verify_system_against_tuple,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _compliant_report() -> dict:
    return {
        "os": {"id": "debian", "version_codename": "trixie", "architecture": "x86_64"},
        "kernel": {
            "release": "7.2.15-93-smoothkernel",
            "is_smoothkernel": True,
            "is_experimental_variant": False,
            "loaded_compute_modules": ["amdgpu", "zfs"],
        },
        "gpus": {
            "drm_devices": [{"card": "card0", "vendor": "AMD", "driver": "amdgpu"}],
            "kfd": {"path": "/dev/kfd", "exists": True, "mode": "0o660"},
            "render_nodes": [{"path": "/dev/dri/renderD128", "exists": True, "mode": "0o660"}],
        },
        "runtimes": {
            "rocm_prefixes": ["/opt/rocm", "/opt/rocm/core-10.2"],
            "tracked_packages": {
                "linux-image-7.2.15-93-smoothkernel": "7.2.15-87",
                "amdrocm10.2-gfx1100": "10.2.0-1",
                "mesa-vulkan-drivers": "26.1.6-1~bpo13+1",
                "firmware-amd-graphics": "20260916-1~bpo13+1",
            },
        },
        "guardrails": {"env_overrides": {}, "etc_ld_so_preload": None},
    }


class TestTuples(unittest.TestCase):
    def test_compare_deb_versions(self) -> None:
        self.assertEqual(compare_deb_versions("26.1.6-1~bpo13+1", "26.1.0"), 1)
        self.assertEqual(compare_deb_versions("25.0.7-2", "26.1.0"), -1)
        self.assertEqual(compare_deb_versions("7.2.15-89~exp.bore.off", "7.2.15-89"), -1)
        self.assertEqual(compare_deb_versions("1:2.0-1", "99.0-1"), 1)
        self.assertEqual(compare_deb_versions("20260916-1~bpo13+1", "20260916"), 1)

    def test_candidate_tuple_passes_compliant_system(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.1-gfx1100.json")
        self.assertEqual(spec["tier"], "qualified")
        res = verify_system_against_tuple(_compliant_report(), spec)
        self.assertTrue(res.passed, msg=f"Unexpected failures: {res.to_dict()}")

    def test_forbidden_package_fails_verification(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.1-gfx1100.json")
        report = _compliant_report()
        report["runtimes"]["tracked_packages"]["amdgpu-dkms"] = "6.12.0"
        res = verify_system_against_tuple(report, spec)
        self.assertFalse(res.passed)
        failed_names = {c.name for c in res.checks if c.status == "fail"}
        self.assertIn("packages.forbidden", failed_names)

    def test_experimental_kernel_variant_fails_verification(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.1-gfx1100.json")
        report = _compliant_report()
        report["kernel"]["release"] = "7.2.15-89-smoothkernel-exp-bore-off"
        report["kernel"]["is_experimental_variant"] = True
        res = verify_system_against_tuple(report, spec)
        self.assertFalse(res.passed)
        failed_names = {c.name for c in res.checks if c.status == "fail"}
        self.assertIn("kernel.variant", failed_names)

    def test_rc_kernel_fails_policy_for_qualified_tuple(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.1-cpu-vulkan.json")
        spec["tier"] = "qualified"
        spec["kernel"]["release_pattern"] = "7.4.0-rc5"
        spec["kernel"]["allow_rc_kernel"] = True  # must still be rejected for qualified tier
        report = _compliant_report()
        report["kernel"]["release"] = "7.4.0-rc5-1-smoothkernel"
        res = verify_system_against_tuple(report, spec)
        self.assertFalse(res.passed)
        self.assertIn("kernel.rc_policy", {c.name for c in res.checks if c.status == "fail"})

    def test_global_ld_preload_fails_guardrail(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.1-gfx1100.json")
        report = _compliant_report()
        report["guardrails"]["env_overrides"] = {"LD_PRELOAD": "/tmp/fake.so"}
        res = verify_system_against_tuple(report, spec)
        self.assertFalse(res.passed)
        failed_names = {c.name for c in res.checks if c.status == "fail"}
        self.assertIn("guardrails.loader", failed_names)

        report2 = _compliant_report()
        report2["guardrails"]["unsafe_kernel_cmdline"] = ["mitigations=off"]
        report2["guardrails"]["global_busy_poll_enabled"] = True
        res2 = verify_system_against_tuple(report2, spec)
        self.assertFalse(res2.passed)
        failed2 = {c.name for c in res2.checks if c.status == "fail"}
        self.assertIn("guardrails.kernel_cmdline", failed2)
        self.assertIn("guardrails.busy_poll", failed2)

    def test_cpu_vulkan_fallback_tuple_passes_without_rocm(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.1-cpu-vulkan.json")
        report = _compliant_report()
        report["runtimes"]["rocm_prefixes"] = []
        report["runtimes"]["tracked_packages"].pop("amdrocm10.2-gfx1100")
        report["gpus"]["kfd"] = {"path": "/dev/kfd", "exists": False}
        res = verify_system_against_tuple(report, spec)
        self.assertTrue(res.passed, msg=f"Unexpected failures: {res.to_dict()}")

    def test_rtx5080_cuda_tuple_passes_and_blocks_unversioned_cuda(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.3-rtx5080-cuda.json")
        report = {
            "os": {"id": "debian", "version_codename": "trixie", "architecture": "x86_64"},
            "kernel": {
                "release": "7.2.15-93-smoothkernel",
                "is_smoothkernel": True,
                "is_experimental_variant": False,
                "loaded_compute_modules": ["nvidia", "nvidia_uvm", "nvidia_drm"],
            },
            "gpus": {
                "drm_devices": [{"card": "card0", "vendor": "NVIDIA", "driver": "nvidia"}],
                "kfd": {"path": "/dev/kfd", "exists": False},
                "nvidiactl": {"path": "/dev/nvidiactl", "exists": True, "mode": "0o666"},
                "render_nodes": [],
            },
            "runtimes": {
                "rocm_prefixes": [],
                "tracked_packages": {
                    "linux-image-7.2.15-93-smoothkernel": "7.2.15-87",
                    "nvidia-kernel-open-dkms": "620.70.10-1",
                    "cuda-toolkit-13-5": "13.5.0-1",
                },
            },
            "guardrails": {"env_overrides": {}, "etc_ld_so_preload": None},
        }
        res = verify_system_against_tuple(report, spec)
        self.assertTrue(res.passed, msg=f"Unexpected failures: {res.to_dict()}")

        report["runtimes"]["tracked_packages"]["cuda"] = "13.5.0-1"
        res_bad = verify_system_against_tuple(report, spec)
        self.assertFalse(res_bad.passed)
        self.assertIn("packages.forbidden", {c.name for c in res_bad.checks if c.status == "fail"})

    def test_intel_arc_tuple_and_apt_pin_renderer(self) -> None:
        intel_spec = load_tuple(REPO_ROOT / "tuples/0.4-intel-sycl-vulkan.json")
        report = _compliant_report()
        report["runtimes"]["tracked_packages"]["firmware-intel-graphics"] = "20260916-1~bpo13+1"
        res = verify_system_against_tuple(report, intel_spec)
        self.assertTrue(res.passed, msg=f"Unexpected failures: {res.to_dict()}")

        rocm_spec = load_tuple(REPO_ROOT / "tuples/0.1-gfx1100.json")
        pins = render_apt_preferences(rocm_spec)
        self.assertIn("Pin-Priority: -1", pins)
        self.assertIn("amdrocm10.2-*", pins)
        self.assertIn("Pin: release n=trixie-backports", pins)

        cuda_spec = load_tuple(REPO_ROOT / "tuples/0.3-rtx5080-cuda.json")
        cuda_pins = render_apt_preferences(cuda_spec)
        self.assertIn("nvidia-kernel-open-dkms cuda-toolkit-13-5", cuda_pins)
        self.assertIn("Pin: origin developer.download.nvidia.com", cuda_pins)

    def test_default_amd_therock_tuple_and_apt_pins(self) -> None:
        therock_spec = load_tuple(REPO_ROOT / "tuples/0.5-amd-therock.json")
        report = _compliant_report()
        report["runtimes"]["rocm_prefixes"] = ["/opt/smoothllm/therock"]
        report["runtimes"]["tracked_packages"].pop("amdrocm10.2-gfx1100", None)
        report["runtimes"]["tracked_packages"]["smoothllm-rocm-therock"] = "0.5.0"
        report["runtimes"]["tracked_packages"]["smoothllm-rocm-therock-gfx906"] = "0.5.0"
        res = verify_system_against_tuple(report, therock_spec)
        self.assertTrue(res.passed, msg=f"Unexpected failures: {res.to_dict()}")

        pins = render_apt_preferences(therock_spec)
        self.assertIn("smoothllm-rocm-therock smoothllm-rocm-therock-*", pins)
        self.assertIn("Pin: release a=smoothllm", pins)
        self.assertNotIn("origin stable.repo.amd.com", pins)


if __name__ == "__main__":
    unittest.main()
