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


if __name__ == "__main__":
    unittest.main()
