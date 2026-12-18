"""Unit tests for hardware-to-tuple recommendation."""

from __future__ import annotations

import unittest

from smoothllm.recommend import FALLBACK_TUPLE_ID, recommend_tuples


class TestRecommend(unittest.TestCase):
    def test_reference_workstation_dual_amd_and_rtx5080(self) -> None:
        report = {
            "gpus": {
                "drm_devices": [
                    {"card": "card0", "vendor": "AMD", "vendor_id": "0x1002", "device_id": "0x744c", "driver": "amdgpu"},
                    {"card": "card1", "vendor": "AMD", "vendor_id": "0x1002", "device_id": "0x744c", "driver": "amdgpu"},
                    {"card": "card2", "vendor": "NVIDIA", "vendor_id": "0x10de", "device_id": "0x2c02", "driver": "nvidia"},
                ]
            }
        }
        rec = recommend_tuples(report)
        self.assertEqual(
            rec["recommended_tuples"],
            ["smoothllm-0.3-rtx5080-cuda-candidate", "smoothllm-0.5-amd-therock"],
        )
        self.assertTrue(rec["requires_proprietary_consent"])
        self.assertIn("smoothllm-mesa-backports", rec["recommended_channel_packages"])
        self.assertIn("smoothllm-cuda-repo", rec["recommended_channel_packages"])
        self.assertIn("smoothllm-rocm-therock", rec["recommended_runtime_packages"])
        self.assertIn("smoothllm-rocm-therock-gfx1100", rec["recommended_runtime_packages"])
        self.assertIn("cuda-toolkit-13-5", rec["recommended_runtime_packages"])
        self.assertEqual(len(rec["matched_devices"]), 3)
        self.assertEqual(rec["unmatched_devices"], [])

    def test_mi50_and_other_amd_gpus_recommend_therock_targets(self) -> None:
        report = {
            "gpus": {
                "drm_devices": [
                    {"card": "card0", "vendor": "AMD", "vendor_id": "0x1002", "device_id": "0x66a1", "driver": "amdgpu"},
                    {"card": "card1", "vendor": "AMD", "vendor_id": "0x1002", "device_id": "0x7550", "driver": "amdgpu"},
                    {"card": "card2", "vendor": "AMD", "vendor_id": "0x1002", "device_id": "0x74a1", "driver": "amdgpu"},
                ]
            }
        }
        rec = recommend_tuples(report)
        self.assertEqual(rec["recommended_tuples"], ["smoothllm-0.5-amd-therock"])
        self.assertFalse(rec["requires_proprietary_consent"])
        for pkg in (
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx906",
            "smoothllm-rocm-therock-gfx1201",
            "smoothllm-rocm-therock-gfx942",
            "smoothllm-backend-radiance-v20",
        ):
            self.assertIn(pkg, rec["recommended_runtime_packages"])

    def test_unknown_gpu_falls_back_to_cpu_vulkan(self) -> None:
        report = {
            "gpus": {
                "drm_devices": [
                    {"card": "card0", "vendor": "AMD", "vendor_id": "0x1002", "device_id": "0x15bf", "driver": "amdgpu"}
                ]
            }
        }
        rec = recommend_tuples(report)
        self.assertEqual(rec["recommended_tuples"], [FALLBACK_TUPLE_ID])
        self.assertFalse(rec["requires_proprietary_consent"])
        self.assertEqual(len(rec["unmatched_devices"]), 1)

    def test_intel_arc_b580_recommends_intel_tuple(self) -> None:
        report = {
            "gpus": {
                "drm_devices": [
                    {"card": "card0", "vendor": "Intel", "vendor_id": "0x8086", "device_id": "0xe20b", "driver": "xe"}
                ]
            }
        }
        rec = recommend_tuples(report)
        self.assertEqual(rec["recommended_tuples"], ["smoothllm-0.4-intel-sycl-vulkan-candidate"])
        self.assertFalse(rec["requires_proprietary_consent"])


if __name__ == "__main__":
    unittest.main()
