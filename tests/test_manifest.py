"""Unit tests for immutable driver/runtime manifest export and SHA-256 determinism."""

from __future__ import annotations

import unittest

from smoothllm.manifest import build_runtime_manifest


class TestRuntimeManifest(unittest.TestCase):
    def test_manifest_sha256_is_deterministic_for_identical_inputs(self) -> None:
        report = {
            "os": {"id": "debian", "version_codename": "trixie"},
            "kernel": {"release": "7.2.15-87-smoothkernel", "is_smoothkernel": True},
            "cpu": {"model_name": "Threadripper 3970X", "x86_64_hwcaps_level": "x86-64-v3"},
            "gpus": {"drm_devices": []},
            "runtimes": {"rocm_prefixes": ["/opt/rocm/core-10.2"], "tracked_packages": {}},
            "guardrails": {"env_overrides": {}},
        }
        topo = {"numa_nodes": [], "nvme_devices": [], "network": {}}
        apt = {"healthy": True, "pin_files": ["90-smoothllm-pins.pref"], "sources": []}
        pwr = {"wol_ready": True, "wol_armed_interfaces": ["eth0"], "sleep": {"suspend_supported": True}}

        m1 = build_runtime_manifest(report=report, topology=topo, apt_status=apt, power_status=pwr)
        m2 = build_runtime_manifest(report=report, topology=topo, apt_status=apt, power_status=pwr)
        self.assertEqual(len(m1["manifest_sha256"]), 64)
        self.assertEqual(m1["manifest_sha256"], m2["manifest_sha256"])

        report_changed = {**report, "kernel": {"release": "7.2.16-90-smoothkernel", "is_smoothkernel": True}}
        m3 = build_runtime_manifest(report=report_changed, topology=topo, apt_status=apt, power_status=pwr)
        self.assertNotEqual(m1["manifest_sha256"], m3["manifest_sha256"])


if __name__ == "__main__":
    unittest.main()
