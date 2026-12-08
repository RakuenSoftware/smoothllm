"""Tests for generated hardware/runtime support matrix synchronization."""

from __future__ import annotations

import unittest
from pathlib import Path

from smoothllm.matrix import render_support_matrix

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestSupportMatrix(unittest.TestCase):
    def test_docs_support_matrix_matches_tuples_directory(self) -> None:
        expected = render_support_matrix(REPO_ROOT / "tuples")
        actual = (REPO_ROOT / "docs/SUPPORT-MATRIX.md").read_text(encoding="utf-8")
        self.assertEqual(
            actual,
            expected,
            "docs/SUPPORT-MATRIX.md is out of sync with tuples/*.json; "
            "regenerate with: PYTHONPATH=src python3 -m smoothllm.diag_cli matrix -o docs/SUPPORT-MATRIX.md",
        )
        self.assertIn("smoothllm-0.1-gfx1100-candidate", actual)
        self.assertIn("smoothllm-0.3-rtx5080-cuda-candidate", actual)
        self.assertIn("smoothllm-0.4-intel-sycl-vulkan-candidate", actual)


if __name__ == "__main__":
    unittest.main()
