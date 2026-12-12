"""Unit tests for llama-bench parsing and variance-aware A/B comparison."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from smoothllm.bench import (
    compare_os_matrix,
    compare_runs,
    compare_suites,
    hash_model_files,
    load_suite,
    parse_llama_bench_json,
    render_comparison_markdown,
    render_os_matrix_markdown,
    render_suite_comparison_markdown,
    resolve_model_shards,
    run_benchmark_suite,
    translate_bench_extra_to_cli_args,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestBench(unittest.TestCase):
    def test_parse_llama_bench_json(self) -> None:
        sample = json.dumps(
            [
                {
                    "n_prompt": 512,
                    "n_gen": 0,
                    "n_batch": 2048,
                    "n_threads": 16,
                    "n_gpu_layers": 99,
                    "avg_ts": 27927.5,
                    "stddev_ts": 45.2,
                    "samples_ts": [27880.0, 27930.0, 27972.5],
                    "build_commit": "527b671",
                    "backends": "Vulkan",
                },
                {
                    "n_prompt": 0,
                    "n_gen": 128,
                    "n_batch": 2048,
                    "n_threads": 16,
                    "n_gpu_layers": 99,
                    "avg_ts": 608.0,
                    "stddev_ts": 10.0,
                    "samples_ts": [598.0, 608.0, 618.0],
                    "build_commit": "527b671",
                    "backends": "Vulkan",
                },
            ]
        )
        rows = parse_llama_bench_json(sample)
        self.assertEqual([r["test"] for r in rows], ["pp512", "tg128"])
        self.assertAlmostEqual(rows[0]["avg_ts"], 27927.5)
        self.assertAlmostEqual(rows[1]["min_ts"], 598.0)

    def test_compare_runs_classifies_noise_improvement_and_regression(self) -> None:
        base = {
            "host_idle": True,
            "model": {"sha256": "abc123"},
            "binary": {"sha256": "bin1"},
            "system": {"kernel": {"release": "6.12.118+deb13-amd64"}},
            "results": [
                {"test": "pp512", "avg_ts": 1000.0, "stddev_ts": 10.0},
                {"test": "tg128", "avg_ts": 100.0, "stddev_ts": 1.0},
                {"test": "pp2048", "avg_ts": 500.0, "stddev_ts": 5.0},
            ],
        }
        cand = {
            "host_idle": True,
            "model": {"sha256": "abc123"},
            "binary": {"sha256": "bin1"},
            "system": {"kernel": {"release": "7.2.15-87-smoothkernel"}},
            "results": [
                {"test": "pp512", "avg_ts": 1005.0, "stddev_ts": 10.0},  # within noise
                {"test": "tg128", "avg_ts": 108.0, "stddev_ts": 1.0},   # improved (> 2*sqrt(2))
                {"test": "pp2048", "avg_ts": 470.0, "stddev_ts": 5.0},  # regressed
            ],
        }
        diff = compare_runs(base, cand, sigma_threshold=2.0)
        self.assertTrue(diff["valid_controlled_comparison"])
        verdicts = {r["test"]: r["verdict"] for r in diff["comparisons"]}
        self.assertEqual(verdicts["pp512"], "within_noise")
        self.assertEqual(verdicts["tg128"], "improved")
        self.assertEqual(verdicts["pp2048"], "regressed")

    def test_compare_runs_warns_on_model_mismatch_and_busy_host(self) -> None:
        base = {
            "host_idle": False,
            "model": {"sha256": "aaa"},
            "binary": {"sha256": "bin1"},
            "system": {"kernel": {"release": "6.12"}},
            "results": [{"test": "tg128", "avg_ts": 100.0, "stddev_ts": 1.0}],
        }
        cand = {
            "host_idle": True,
            "model": {"sha256": "bbb"},
            "binary": {"sha256": "bin1"},
            "system": {"kernel": {"release": "7.2"}},
            "results": [{"test": "tg128", "avg_ts": 110.0, "stddev_ts": 1.0}],
        }
        diff = compare_runs(base, cand)
        self.assertFalse(diff["valid_controlled_comparison"])
        self.assertEqual(len(diff["warnings"]), 2)

    def test_compare_runs_matches_by_config_and_flags_ambiguous_or_missing(self) -> None:
        base = {
            "host_idle": True,
            "model": {"sha256": "abc123"},
            "binary": {"sha256": "bin1"},
            "system": {"kernel": {"release": "6.12"}},
            "results": [
                {"test": "tg128", "n_threads": 8, "avg_ts": 50.0, "stddev_ts": 1.0},
                {"test": "tg128", "n_threads": 16, "avg_ts": 60.0, "stddev_ts": 1.0},
            ],
        }
        cand_reversed = {
            "host_idle": True,
            "model": {"sha256": "abc123"},
            "binary": {"sha256": "bin1"},
            "system": {"kernel": {"release": "6.12"}},
            "results": [
                {"test": "tg128", "n_threads": 16, "avg_ts": 60.0, "stddev_ts": 1.0},
                {"test": "tg128", "n_threads": 8, "avg_ts": 50.0, "stddev_ts": 1.0},
            ],
        }
        diff = compare_runs(base, cand_reversed)
        self.assertTrue(diff["valid_controlled_comparison"])
        self.assertEqual(len(diff["comparisons"]), 2)
        for row in diff["comparisons"]:
            self.assertEqual(row["delta_pct"], 0.0)
            self.assertEqual(row["verdict"], "within_noise")

        # Ambiguous duplicate identical key + missing key
        cand_bad = {
            "host_idle": True,
            "model": {"sha256": "abc123"},
            "binary": {"sha256": "bin1"},
            "system": {"kernel": {"release": "6.12"}},
            "results": [
                {"test": "tg128", "n_threads": 8, "avg_ts": 50.0, "stddev_ts": 1.0},
                {"test": "tg128", "n_threads": 8, "avg_ts": 52.0, "stddev_ts": 1.0},
            ],
        }
        diff_bad = compare_runs(base, cand_bad)
        self.assertFalse(diff_bad["valid_controlled_comparison"])
        self.assertEqual(diff_bad["comparisons"], [])
        self.assertTrue(any("ambiguous" in w for w in diff_bad["warnings"]))
        self.assertTrue(any("missing candidate" in w for w in diff_bad["warnings"]))

    def test_render_comparison_markdown_includes_table_and_metadata(self) -> None:
        base = {
            "host_idle": True,
            "model": {"sha256": "1234567890abcdef1234"},
            "binary": {"sha256": "fedcba0987654321fedc"},
            "system": {
                "os": {"pretty_name": "Debian GNU/Linux 13 (trixie)"},
                "kernel": {"release": "6.12.118+deb13-amd64"},
                "cpu": {"model_name": "AMD Ryzen Threadripper 3970X"},
            },
            "results": [{"test": "tg128", "avg_ts": 500.0, "stddev_ts": 5.0}],
        }
        cand = {
            "host_idle": True,
            "model": {"sha256": "1234567890abcdef1234"},
            "binary": {"sha256": "fedcba0987654321fedc"},
            "system": {
                "os": {"pretty_name": "SmoothLLM 0.1"},
                "kernel": {"release": "7.2.15-87-smoothkernel"},
                "cpu": {"model_name": "AMD Ryzen Threadripper 3970X"},
            },
            "results": [{"test": "tg128", "avg_ts": 530.0, "stddev_ts": 5.0}],
        }
        md = render_comparison_markdown(base, cand)
        self.assertIn("# SmoothLLM Controlled Benchmark Comparison", md)
        self.assertIn("`tg128`", md)
        self.assertIn("**improved**", md)
        self.assertIn("`7.2.15-87-smoothkernel`", md)

    def test_run_benchmark_suite_with_mock_llama_bench(self) -> None:
        suite = load_suite(REPO_ROOT / "bench/suites/0.1-baseline.json")
        self.assertEqual(suite["suite_id"], "smoothllm-0.1-baseline")
        self.assertEqual(len(suite["cases"]), 3)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            model = tmp_path / "tiny.gguf"
            model.write_bytes(b"GGUF-mock-model")

            fake_bench = tmp_path / "llama-bench"
            fake_bench.write_text(
                "#!/usr/bin/env python3\n"
                "import json\n"
                "print(json.dumps([\n"
                "  {'n_prompt': 512, 'n_gen': 0, 'avg_ts': 1000.0, 'stddev_ts': 5.0, 'samples_ts': [995.0, 1005.0]},\n"
                "  {'n_prompt': 0, 'n_gen': 128, 'avg_ts': 200.0, 'stddev_ts': 2.0, 'samples_ts': [198.0, 202.0]}\n"
                "]))\n",
                encoding="utf-8",
            )
            fake_bench.chmod(fake_bench.stat().st_mode | stat.S_IXUSR)

            out_dir = tmp_path / "out"
            summary = run_benchmark_suite(
                suite_path=REPO_ROOT / "bench/suites/0.1-baseline.json",
                llama_bench=str(fake_bench),
                model_path=model,
                output_dir=out_dir,
                require_idle=False,
                repeats_override=2,
            )
            self.assertEqual(len(summary["cases"]), 3)
            self.assertTrue((out_dir / "suite-summary.json").is_file())
            self.assertTrue((out_dir / "gpu_short_ctx.json").is_file())
            self.assertTrue((out_dir / "cpu_fallback.json").is_file())

    def test_compare_suites_and_markdown_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            b_dir = Path(tmp) / "base"
            c_dir = Path(tmp) / "cand"
            b_dir.mkdir()
            c_dir.mkdir()

            base_case = {
                "host_idle": True,
                "model": {"sha256": "m1"},
                "binary": {"sha256": "b1"},
                "system": {"kernel": {"release": "6.12.118+deb13-amd64"}},
                "results": [{"test": "tg128", "avg_ts": 500.0, "stddev_ts": 2.0}],
            }
            cand_case = {
                "host_idle": True,
                "model": {"sha256": "m1"},
                "binary": {"sha256": "b1"},
                "system": {"kernel": {"release": "7.2.15-87-smoothkernel"}},
                "results": [{"test": "tg128", "avg_ts": 525.0, "stddev_ts": 2.0}],
            }
            (b_dir / "gpu_short_ctx.json").write_text(json.dumps(base_case), encoding="utf-8")
            (c_dir / "gpu_short_ctx.json").write_text(json.dumps(cand_case), encoding="utf-8")

            diff = compare_suites(b_dir, c_dir)
            self.assertTrue(diff["valid_controlled_comparison"])
            self.assertEqual(len(diff["cases"]), 1)
            self.assertEqual(diff["cases"][0]["comparisons"][0]["verdict"], "improved")

            md = render_suite_comparison_markdown(b_dir, c_dir)
            self.assertIn("## Case `gpu_short_ctx`", md)
            self.assertIn("**improved**", md)

    def test_compare_os_matrix_renders_multi_os_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, kernel, tg in (
                ("debian13", "6.12.118+deb13-amd64", 500.0),
                ("ubuntu", "6.11.0-generic", 502.0),
                ("cachyos", "7.3.3-1-cachyos", 518.0),
                ("smoothllm", "7.2.15-87-smoothkernel", 525.0),
            ):
                d = root / name
                d.mkdir()
                (d / "gpu_short_ctx.json").write_text(
                    json.dumps(
                        {
                            "host_idle": True,
                            "model": {"sha256": "m1"},
                            "binary": {"sha256": "b1"},
                            "system": {"kernel": {"release": kernel}},
                            "results": [{"test": "tg128", "avg_ts": tg, "stddev_ts": 2.0}],
                        }
                    ),
                    encoding="utf-8",
                )

            mat = compare_os_matrix(
                baseline_name="debian13",
                baseline_dir=root / "debian13",
                arms={
                    "ubuntu": root / "ubuntu",
                    "cachyos": root / "cachyos",
                    "smoothllm": root / "smoothllm",
                },
            )
            self.assertTrue(mat["valid_controlled_comparison"])
            self.assertEqual(set(mat["arms"].keys()), {"ubuntu", "cachyos", "smoothllm"})

            md = render_os_matrix_markdown(
                baseline_name="debian13",
                baseline_dir=root / "debian13",
                arms={
                    "ubuntu": root / "ubuntu",
                    "cachyos": root / "cachyos",
                    "smoothllm": root / "smoothllm",
                },
            )
            self.assertIn("cachyos (t/s, Δ%)", md)
            self.assertIn("smoothllm (t/s, Δ%)", md)
            self.assertIn("ubuntu (t/s, Δ%)", md)

    def test_translate_bench_extra_to_cli_args_preserves_placement(self) -> None:
        args = translate_bench_extra_to_cli_args(
            ["-ngl", "0", "-t", "16", "-sm", "layer", "-mmp", "0", "-fa", "1", "--mlock"]
        )
        self.assertEqual(args, ["-ngl", "0", "-t", "16", "-sm", "layer", "--no-mmap", "--mlock"])

    def test_resolve_and_hash_multi_shard_gguf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s1 = root / "model-00001-of-00002.gguf"
            s2 = root / "model-00002-of-00002.gguf"
            s1.write_bytes(b"shard-one")
            s2.write_bytes(b"shard-two-longer")

            shards = resolve_model_shards(s1)
            self.assertEqual([p.name for p in shards], [s1.name, s2.name])

            info = hash_model_files(s1)
            self.assertEqual(info["shard_count"], 2)
            self.assertEqual(info["size_bytes"], len(b"shard-one") + len(b"shard-two-longer"))
            self.assertEqual(len(info["shards"]), 2)


if __name__ == "__main__":
    unittest.main()
