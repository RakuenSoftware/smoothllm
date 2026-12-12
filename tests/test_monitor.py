"""Unit tests for sustained-load thermal and power monitoring."""

from __future__ import annotations

import sys
import unittest

from smoothllm.monitor import run_monitor, summarize_samples


class TestMonitor(unittest.TestCase):
    def test_summarize_samples_aggregates_and_flags_thermal_excursion(self) -> None:
        samples = [
            {
                "sensors": [
                    {
                        "name": "amdgpu",
                        "temps_c": {"edge": 65.0, "junction": 82.0},
                        "power_w": {"PPT": 280.0},
                    }
                ]
            },
            {
                "sensors": [
                    {
                        "name": "amdgpu",
                        "temps_c": {"edge": 72.0, "junction": 97.5},
                        "power_w": {"PPT": 320.0},
                    }
                ]
            },
        ]
        summary = summarize_samples(samples, max_temp_c=95.0)
        self.assertFalse(summary["thermal_stable"])
        self.assertEqual(len(summary["thermal_excursions"]), 1)
        self.assertEqual(summary["thermal_excursions"][0]["sensor"], "amdgpu.junction")
        self.assertEqual(summary["power_w"]["amdgpu.PPT"]["mean"], 300.0)
        self.assertEqual(summary["temperatures_c"]["amdgpu.edge"]["max"], 72.0)

    def test_run_monitor_wraps_short_command(self) -> None:
        res = run_monitor(
            interval_s=0.02,
            max_samples=5,
            max_temp_c=110.0,
            command=[sys.executable, "-c", "import time; time.sleep(0.05)"],
        )
        self.assertEqual(res["command_returncode"], 0)
        self.assertGreaterEqual(res["summary"]["sample_count"], 1)
        self.assertTrue(res["summary"]["thermal_stable"])
        self.assertIsNotNone(res["last_sample_utc"])

    def test_summarize_samples_tracks_dual_gpus_separately(self) -> None:
        # With PCI addresses
        pci_samples = [
            {
                "sensors": [
                    {"device": "hwmon2", "name": "amdgpu", "pci_address": "0000:03:00.0", "temps_c": {"edge": 60.0}, "power_w": {"PPT": 100.0}},
                    {"device": "hwmon3", "name": "amdgpu", "pci_address": "0000:07:00.0", "temps_c": {"edge": 75.0}, "power_w": {"PPT": 300.0}},
                ]
            }
        ]
        pci_sum = summarize_samples(pci_samples)
        self.assertEqual(pci_sum["power_w"]["amdgpu[0000:03:00.0].PPT"]["mean"], 100.0)
        self.assertEqual(pci_sum["power_w"]["amdgpu[0000:07:00.0].PPT"]["mean"], 300.0)
        self.assertNotIn("amdgpu.PPT", pci_sum["power_w"])

        # Without PCI addresses or hwmon IDs (same-name collision in one sample)
        plain_samples = [
            {
                "sensors": [
                    {"name": "amdgpu", "temps_c": {}, "power_w": {"PPT": 100.0}},
                    {"name": "amdgpu", "temps_c": {}, "power_w": {"PPT": 300.0}},
                ]
            }
        ]
        plain_sum = summarize_samples(plain_samples)
        self.assertEqual(plain_sum["power_w"]["amdgpu#0.PPT"]["mean"], 100.0)
        self.assertEqual(plain_sum["power_w"]["amdgpu#1.PPT"]["mean"], 300.0)

    def test_run_monitor_flags_sampling_truncation(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            res = run_monitor(
                interval_s=0.01,
                max_samples=1,
                max_temp_c=110.0,
                command=[sys.executable, "-c", "import time; time.sleep(0.5)"],
                root=Path(tmp),
            )
        self.assertEqual(res["command_returncode"], 0)
        self.assertTrue(res["sampling_truncated"])
        self.assertEqual(res["summary"]["sample_count"], 1)


if __name__ == "__main__":
    unittest.main()
