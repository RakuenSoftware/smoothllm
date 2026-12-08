"""Unit tests for the unified SmoothLLM release qualification gate."""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path

from smoothllm.gate import evaluate_qualification_gate
from smoothllm.tuples import load_tuple

REPO_ROOT = Path(__file__).resolve().parent.parent


def _compliant_report() -> dict:
    return {
        "os": {"id": "debian", "version_codename": "trixie", "architecture": "x86_64"},
        "kernel": {
            "release": "7.2.15-87-smoothkernel",
            "is_smoothkernel": True,
            "is_experimental_variant": False,
            "loaded_compute_modules": ["amdgpu"],
        },
        "gpus": {
            "drm_devices": [{"card": "card0", "vendor": "AMD", "driver": "amdgpu"}],
            "kfd": {"path": "/dev/kfd", "exists": True, "mode": "0o660"},
            "render_nodes": [{"path": "/dev/dri/renderD128", "exists": True, "mode": "0o660"}],
        },
        "runtimes": {
            "rocm_prefixes": ["/opt/rocm", "/opt/rocm/core-10.2"],
            "tracked_packages": {
                "linux-image-7.2.15-87-smoothkernel": "7.2.15-87",
                "amdrocm10.2-gfx1100": "10.2.0-1",
                "mesa-vulkan-drivers": "26.1.6-1~bpo13+1",
                "firmware-amd-graphics": "20260916-1~bpo13+1",
            },
        },
        "guardrails": {"env_overrides": {}, "etc_ld_so_preload": None},
    }


class TestQualificationGate(unittest.TestCase):
    def test_gate_passes_healthy_system_with_rollback_and_binary(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.1-gfx1100.json")
        topo = {
            "gpus": [
                {
                    "card": "card0",
                    "current_link_speed": "16.0 GT/s PCIe",
                    "max_link_speed": "16.0 GT/s PCIe",
                    "current_link_width": 16,
                    "max_link_width": 16,
                    "pcie_width_degraded": False,
                    "pcie_speed_degraded": False,
                }
            ]
        }
        rb = {"rollback_available": True, "fallback_candidates": ["6.12.118+deb13-amd64"]}
        py_bin = shutil.which("python3")
        binaries = [Path(py_bin)] if py_bin else []

        res = evaluate_qualification_gate(
            report=_compliant_report(),
            tuple_spec=spec,
            topology=topo,
            rollback_status=rb,
            binary_paths=binaries,
            require_rollback=True,
            fail_on_pcie_degraded=True,
        )
        self.assertTrue(res["passed"], msg=res)
        self.assertEqual(res["summary"]["fail"], 0)

    def test_gate_fails_on_missing_rollback_and_degraded_pcie_when_strict(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.1-gfx1100.json")
        topo = {
            "gpus": [
                {
                    "card": "card0",
                    "current_link_speed": "8.0 GT/s PCIe",
                    "max_link_speed": "16.0 GT/s PCIe",
                    "current_link_width": 8,
                    "max_link_width": 16,
                    "pcie_width_degraded": True,
                    "pcie_speed_degraded": True,
                }
            ]
        }
        rb = {"rollback_available": False, "fallback_candidates": []}
        res = evaluate_qualification_gate(
            report=_compliant_report(),
            tuple_spec=spec,
            topology=topo,
            rollback_status=rb,
            require_rollback=True,
            fail_on_pcie_degraded=True,
        )
        self.assertFalse(res["passed"])
        failed = {c["name"] for c in res["checks"] if c["status"] == "fail"}
        self.assertIn("topology.pcie_link", failed)
        self.assertIn("rollback.ready", failed)


if __name__ == "__main__":
    unittest.main()
