"""Unit tests for model file sequential and mmap loading benchmark."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smoothllm.load_bench import run_load_benchmark


class TestLoadBench(unittest.TestCase):
    def test_run_load_benchmark_read_and_mmap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / "mock.gguf"
            model.write_bytes(b"\xab" * (2 * 1024 * 1024))  # 2 MiB

            res = run_load_benchmark(model, mode="both", repeats=2)
            self.assertEqual(res["file"]["size_bytes"], 2 * 1024 * 1024)
            self.assertIn("read", res["results"])
            self.assertIn("mmap", res["results"])
            self.assertEqual(res["results"]["read"]["repeats"], 2)
            self.assertGreater(res["results"]["read"]["avg_mib_per_sec"], 0.0)
            self.assertGreater(res["results"]["mmap"]["avg_mib_per_sec"], 0.0)
            self.assertIn("minor_faults", res["results"]["mmap"]["runs"][0])
            self.assertEqual(res["execution_order"], ["read", "mmap"])
            self.assertEqual(len(res["warnings"]), 1)
            self.assertEqual(res["results"]["read"]["work"], "full_sequential_read")
            self.assertEqual(res["results"]["mmap"]["work"], "one_byte_per_4k_page_touch")

            single = run_load_benchmark(model, mode="read", repeats=1)
            self.assertEqual(single["warnings"], [])
            self.assertEqual(single["execution_order"], ["read"])


if __name__ == "__main__":
    unittest.main()
