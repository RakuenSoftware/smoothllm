"""Unit tests for SmoothLLM TuneD profiles and guardrail compliance."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smoothllm.profiles import list_profiles, select_profile

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = REPO_ROOT / "packaging/tuned/profiles"


class TestProfiles(unittest.TestCase):
    def test_packaged_profiles_load_and_respect_guardrails(self) -> None:
        profiles = list_profiles(search_dirs=(PROFILES_DIR,))
        names = {p["name"] for p in profiles}
        self.assertEqual(
            names,
            {"smoothllm-general", "smoothllm-performance", "smoothllm-efficiency"},
        )

        forbidden_tokens = (
            "mitigations=off",
            "iommu=off",
            "nowatchdog",
            "LD_PRELOAD",
            "LD_LIBRARY_PATH",
            "isolated_cores",
        )
        for prof in profiles:
            self.assertTrue(prof["summary"], f"Missing summary in {prof['name']}")
            raw = Path(prof["path"]).read_text(encoding="utf-8")
            for token in forbidden_tokens:
                self.assertNotIn(token, raw, f"Guardrail violation '{token}' in {prof['name']}")

    def test_etc_override_takes_precedence_over_usr_lib(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            etc_dir = Path(tmp) / "etc"
            override = etc_dir / "smoothllm-general"
            override.mkdir(parents=True)
            (override / "tuned.conf").write_text(
                "[main]\nsummary=Admin custom override\ninclude=balanced\n",
                encoding="utf-8",
            )
            profiles = list_profiles(search_dirs=(etc_dir, PROFILES_DIR))
            by_name = {p["name"]: p for p in profiles}
            self.assertEqual(by_name["smoothllm-general"]["summary"], "Admin custom override")

    def test_select_profile_dry_run_and_unknown_rejection(self) -> None:
        res = select_profile(
            "smoothllm-general",
            search_dirs=(PROFILES_DIR,),
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        self.assertFalse(res["changed"])
        self.assertEqual(res["command"], ["tuned-adm", "profile", "smoothllm-general"])

        with self.assertRaises(ValueError):
            select_profile("nonexistent-profile", search_dirs=(PROFILES_DIR,), dry_run=True)


if __name__ == "__main__":
    unittest.main()
