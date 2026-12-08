"""Unit tests for SmoothLLM APT sources, pins, and GPG keyring health checks."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smoothllm.apt_check import inspect_apt_config


class TestAptCheck(unittest.TestCase):
    def test_detects_missing_keyring_and_passes_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/apt/sources.list.d").mkdir(parents=True)
            (root / "etc/apt/preferences.d").mkdir(parents=True)
            (root / "usr/share/keyrings").mkdir(parents=True)

            (root / "etc/apt/sources.list.d/smoothllm-rocm.sources").write_text(
                "Types: deb\nURIs: https://stable.repo.amd.com/rocm/core/packages/debian13/\n"
                "Suites: stable\nComponents: main\n"
                "Signed-By: /usr/share/keyrings/amd-rocm-archive-keyring.gpg\n",
                encoding="utf-8",
            )
            (root / "etc/apt/preferences.d/90-smoothllm-pins.pref").write_text(
                "Package: amdgpu-dkms\nPin: release *\nPin-Priority: -1\n",
                encoding="utf-8",
            )

            # Before keyring exists
            res_missing = inspect_apt_config(root=root)
            self.assertFalse(res_missing["healthy"])
            self.assertIn(
                "/usr/share/keyrings/amd-rocm-archive-keyring.gpg",
                res_missing["missing_keyrings"],
            )

            # After keyring is installed
            (root / "usr/share/keyrings/amd-rocm-archive-keyring.gpg").write_bytes(b"gpg")
            res_ok = inspect_apt_config(root=root)
            self.assertTrue(res_ok["healthy"])
            self.assertEqual(res_ok["missing_keyrings"], [])
            self.assertEqual(res_ok["pin_files"], ["90-smoothllm-pins.pref"])


if __name__ == "__main__":
    unittest.main()
