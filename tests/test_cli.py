"""End-to-end CLI regression tests for smoothllm-diag and smoothllm-bench."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from smoothllm import bench_cli, diag_cli, power_cli

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestDiagCLI(unittest.TestCase):
    def _run_diag(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = diag_cli.main(argv)
        return rc, buf.getvalue()

    def test_inspect_topology_recommend_rollback_profile_json(self) -> None:
        for subcmd in (
            ["inspect", "--json"],
            ["topology", "--json"],
            ["recommend", "--json"],
            ["rollback", "status", "--json"],
            ["rollback", "plan", "--json"],
            ["profile", "list", "--profile-dir", str(REPO_ROOT / "packaging/tuned/profiles"), "--json"],
        ):
            rc, out = self._run_diag(subcmd)
            self.assertEqual(rc, 0, f"failed subcmd: {subcmd}")
            parsed = json.loads(out)
            self.assertIsInstance(parsed, dict)

    def test_tuple_render_pins_and_matrix_stdout(self) -> None:
        rc, pins = self._run_diag(["tuple", "render-pins", str(REPO_ROOT / "tuples/0.1-gfx1100.json")])
        self.assertEqual(rc, 0)
        self.assertIn("Pin-Priority: -1", pins)

        rc, mat = self._run_diag(["matrix", "--tuples-dir", str(REPO_ROOT / "tuples")])
        self.assertEqual(rc, 0)
        self.assertIn("# SmoothLLM Hardware & Runtime Support Matrix", mat)


class TestBenchCLI(unittest.TestCase):
    def _run_bench(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = bench_cli.main(argv)
        return rc, buf.getvalue()

    def test_compare_and_report_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_base = Path(tmp) / "base.json"
            p_cand = Path(tmp) / "cand.json"
            p_base.write_text(
                json.dumps(
                    {
                        "host_idle": True,
                        "model": {"sha256": "abc"},
                        "binary": {"sha256": "bin"},
                        "system": {"kernel": {"release": "6.12"}},
                        "results": [{"test": "tg128", "avg_ts": 100.0, "stddev_ts": 1.0}],
                    }
                ),
                encoding="utf-8",
            )
            p_cand.write_text(
                json.dumps(
                    {
                        "host_idle": True,
                        "model": {"sha256": "abc"},
                        "binary": {"sha256": "bin"},
                        "system": {"kernel": {"release": "7.2"}},
                        "results": [{"test": "tg128", "avg_ts": 106.0, "stddev_ts": 1.0}],
                    }
                ),
                encoding="utf-8",
            )

            rc, out = self._run_bench(["compare", str(p_base), str(p_cand), "--json"])
            self.assertEqual(rc, 0)
            diff = json.loads(out)
            self.assertEqual(diff["comparisons"][0]["verdict"], "improved")

            rc, md = self._run_bench(["report", str(p_base), str(p_cand)])
            self.assertEqual(rc, 0)
            self.assertIn("**improved**", md)

    def test_compare_serve_repeats_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            b_paths = []
            c_paths = []
            for idx, (rps_b, rps_c) in enumerate(((10.0, 12.0), (10.2, 12.2))):
                pb = root / f"b{idx}.json"
                pc = root / f"c{idx}.json"
                pb.write_text(
                    json.dumps({"summary": {"requests_failed": 0, "requests_per_sec": rps_b}}),
                    encoding="utf-8",
                )
                pc.write_text(
                    json.dumps({"summary": {"requests_failed": 0, "requests_per_sec": rps_c}}),
                    encoding="utf-8",
                )
                b_paths.append(str(pb))
                c_paths.append(str(pc))

            rc, out = self._run_bench(
                ["compare-serve-repeats", "--baseline", *b_paths, "--candidate", *c_paths, "--json"]
            )
            self.assertEqual(rc, 0)
            diff = json.loads(out)
            self.assertTrue(diff["valid_controlled_comparison"])
            self.assertEqual(diff["metrics"]["requests_per_sec"]["verdict"], "improved")


class TestPowerCLI(unittest.TestCase):
    def test_power_status_json(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = power_cli.main(["status", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertIn("wol_ready", parsed)
        self.assertIn("sleep", parsed)


if __name__ == "__main__":
    unittest.main()
