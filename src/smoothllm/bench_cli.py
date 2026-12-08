"""CLI entry point for smoothllm-bench."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from smoothllm import __version__
from smoothllm.bench import (
    compare_os_matrix,
    compare_runs,
    compare_suites,
    render_comparison_markdown,
    render_os_matrix_markdown,
    render_suite_comparison_markdown,
    run_benchmark_suite,
    run_correctness_gate,
    run_llama_bench,
)
from smoothllm.load_bench import run_load_benchmark
from smoothllm.monitor import run_monitor
from smoothllm.serving_bench import compare_serving_runs, run_serving_benchmark


def _cmd_run(args: argparse.Namespace) -> int:
    try:
        report = run_llama_bench(
            llama_bench=args.llama_bench,
            model_path=Path(args.model),
            prompt_tokens=args.prompt_tokens,
            gen_tokens=args.gen_tokens,
            repeats=args.repeats,
            extra_args=args.extra,
            require_idle=args.require_idle,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.llama_cli:
        report["correctness_gate"] = run_correctness_gate(
            llama_cli=args.llama_cli,
            model_path=Path(args.model),
        )

    text = json.dumps(report, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)

    if args.llama_cli and not report["correctness_gate"].get("passed"):
        return 1
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    candidate = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
    diff = compare_runs(baseline, candidate, sigma_threshold=args.sigma)

    if args.json:
        print(json.dumps(diff, indent=2))
    else:
        print(
            f"SmoothLLM Benchmark Comparison "
            f"({diff['baseline_kernel']} -> {diff['candidate_kernel']}, "
            f"threshold={diff['sigma_threshold']} sigma)"
        )
        for warn in diff["warnings"]:
            print(f"  [WARN] {warn}")
        for row in diff["comparisons"]:
            print(
                f"  {row['test']:>8}: "
                f"{row['baseline_avg_ts']:8.2f} ± {row['baseline_sd']:5.2f} -> "
                f"{row['candidate_avg_ts']:8.2f} ± {row['candidate_sd']:5.2f} t/s "
                f"({row['delta_pct']:+6.2f}%, {row['verdict']})"
            )
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    candidate = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
    md = render_comparison_markdown(
        baseline,
        candidate,
        sigma_threshold=args.sigma,
        title=args.title,
    )
    if args.output:
        Path(args.output).write_text(md, encoding="utf-8")
    else:
        print(md, end="")
    return 0


def _cmd_suite(args: argparse.Namespace) -> int:
    try:
        summary = run_benchmark_suite(
            suite_path=Path(args.suite),
            llama_bench=args.llama_bench,
            model_path=Path(args.model),
            output_dir=Path(args.output_dir),
            require_idle=args.require_idle,
            repeats_override=args.repeats,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


def _cmd_compare_suite(args: argparse.Namespace) -> int:
    b_dir = Path(args.baseline_dir)
    c_dir = Path(args.candidate_dir)
    if args.markdown:
        out = render_suite_comparison_markdown(
            b_dir,
            c_dir,
            sigma_threshold=args.sigma,
            title=args.title,
        )
    else:
        diff = compare_suites(b_dir, c_dir, sigma_threshold=args.sigma)
        out = json.dumps(diff, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
    else:
        print(out, end="")
    return 0


def _cmd_monitor(args: argparse.Namespace) -> int:
    cmd = args.command_args
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    res = run_monitor(
        interval_s=args.interval,
        max_samples=args.samples,
        max_temp_c=args.max_temp_c,
        command=cmd or None,
    )
    out = json.dumps(res, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
    else:
        print(out, end="")
    if res["command_returncode"] not in (None, 0):
        return int(res["command_returncode"])
    return 0 if res["summary"]["thermal_stable"] else 1


def _cmd_serve(args: argparse.Namespace) -> int:
    res = run_serving_benchmark(
        url=args.url,
        model=args.model,
        prompt=args.prompt,
        max_tokens=args.max_tokens,
        requests=args.requests,
        concurrency=args.concurrency,
        warmup=args.warmup,
        seed=args.seed,
    )
    out = json.dumps(res, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
    else:
        print(out, end="")
    return 0 if res["summary"]["requests_failed"] == 0 else 1


def _cmd_compare_serve(args: argparse.Namespace) -> int:
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    candidate = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
    diff = compare_serving_runs(baseline, candidate)
    if args.json:
        print(json.dumps(diff, indent=2))
    else:
        print(
            f"SmoothLLM Serving Comparison "
            f"({diff['baseline_kernel']} -> {diff['candidate_kernel']})"
        )
        for warn in diff["warnings"]:
            print(f"  [WARN] {warn}")
        for metric in ("ttft_ms", "inter_token_latency_ms"):
            p50 = diff[metric]["p50"]
            p99 = diff[metric]["p99"]
            print(
                f"  {metric:22s}: "
                f"p50 {p50['baseline']} -> {p50['candidate']} ms ({p50['delta_pct']:+}%), "
                f"p99 {p99['baseline']} -> {p99['candidate']} ms ({p99['delta_pct']:+}%)"
            )
        rps = diff["requests_per_sec"]
        print(
            f"  {'requests_per_sec':22s}: "
            f"{rps['baseline']} -> {rps['candidate']} req/s ({rps['delta_pct']:+}%)"
        )
    return 0


def _cmd_load_time(args: argparse.Namespace) -> int:
    try:
        res = run_load_benchmark(
            path=Path(args.file),
            mode=args.mode,
            repeats=args.repeats,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    out = json.dumps(res, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
    else:
        print(out, end="")
    return 0


def _parse_named_dir(spec: str) -> tuple[str, Path]:
    if "=" not in spec:
        raise ValueError(f"Expected name=dir, got {spec!r}")
    name, path_s = spec.split("=", 1)
    return name.strip(), Path(path_s.strip())


def _cmd_compare_os(args: argparse.Namespace) -> int:
    try:
        base_name, base_dir = _parse_named_dir(args.baseline)
        arms = dict(_parse_named_dir(item) for item in args.arm)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.markdown:
        out = render_os_matrix_markdown(
            baseline_name=base_name,
            baseline_dir=base_dir,
            arms=arms,
            sigma_threshold=args.sigma,
            title=args.title,
        )
    else:
        diff = compare_os_matrix(
            baseline_name=base_name,
            baseline_dir=base_dir,
            arms=arms,
            sigma_threshold=args.sigma,
        )
        out = json.dumps(diff, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
    else:
        print(out, end="")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-bench",
        description="Reproducible llama.cpp benchmark runner and variance-aware comparator.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run llama-bench and capture a reproducible manifest")
    p_run.add_argument("--model", required=True, help="Path to GGUF model file")
    p_run.add_argument("--llama-bench", default="llama-bench", help="Path to llama-bench binary")
    p_run.add_argument("--llama-cli", help="Optional llama-cli binary for greedy correctness gate")
    p_run.add_argument("-p", "--prompt-tokens", type=int, default=512)
    p_run.add_argument("-n", "--gen-tokens", type=int, default=128)
    p_run.add_argument("-r", "--repeats", type=int, default=5)
    p_run.add_argument(
        "--require-idle",
        action="store_true",
        help="Fail if host load or GPU VRAM indicates active workloads",
    )
    p_run.add_argument("--output", "-o", help="Write JSON results to file instead of stdout")
    p_run.add_argument(
        "--extra",
        nargs=argparse.REMAINDER,
        default=[],
        help="Extra flags forwarded directly to llama-bench",
    )
    p_run.set_defaults(func=_cmd_run)

    p_cmp = sub.add_parser("compare", help="Compare baseline and candidate benchmark JSON files")
    p_cmp.add_argument("baseline", help="Path to baseline benchmark JSON")
    p_cmp.add_argument("candidate", help="Path to candidate benchmark JSON")
    p_cmp.add_argument(
        "--sigma",
        type=float,
        default=2.0,
        help="Combined-sigma threshold to distinguish real changes from noise (default: 2.0)",
    )
    p_cmp.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_cmp.set_defaults(func=_cmd_compare)

    p_rep = sub.add_parser("report", help="Render a Markdown comparison report from two benchmark JSON files")
    p_rep.add_argument("baseline", help="Path to baseline benchmark JSON")
    p_rep.add_argument("candidate", help="Path to candidate benchmark JSON")
    p_rep.add_argument("--sigma", type=float, default=2.0, help="Combined-sigma threshold (default: 2.0)")
    p_rep.add_argument("--title", default="SmoothLLM Controlled Benchmark Comparison")
    p_rep.add_argument("--output", "-o", help="Write Markdown report to file instead of stdout")
    p_rep.set_defaults(func=_cmd_report)

    p_suite = sub.add_parser("suite", help="Run a declarative multi-case benchmark suite")
    p_suite.add_argument("suite", help="Path to suite JSON file (e.g. bench/suites/0.1-baseline.json)")
    p_suite.add_argument("--model", required=True, help="Path to GGUF model file")
    p_suite.add_argument("--llama-bench", default="llama-bench", help="Path to llama-bench binary")
    p_suite.add_argument("--output-dir", "-o", required=True, help="Directory for raw JSON results")
    p_suite.add_argument("-r", "--repeats", type=int, help="Override repeat count for all cases")
    p_suite.add_argument(
        "--require-idle",
        action="store_true",
        help="Fail if host load or GPU VRAM indicates active workloads",
    )
    p_suite.set_defaults(func=_cmd_suite)

    p_cs = sub.add_parser("compare-suite", help="Compare two benchmark suite output directories")
    p_cs.add_argument("baseline_dir", help="Baseline suite output directory")
    p_cs.add_argument("candidate_dir", help="Candidate suite output directory")
    p_cs.add_argument("--sigma", type=float, default=2.0, help="Combined-sigma threshold (default: 2.0)")
    p_cs.add_argument("--markdown", action="store_true", help="Emit Markdown instead of JSON")
    p_cs.add_argument("--title", default="SmoothLLM Suite Comparison")
    p_cs.add_argument("--output", "-o", help="Write output to file instead of stdout")
    p_cs.set_defaults(func=_cmd_compare_suite)

    p_cos = sub.add_parser("compare-os", help="Compare multiple OS suite directories against one baseline OS")
    p_cos.add_argument("--baseline", required=True, help="Baseline OS as name=dir (e.g. debian13=./results/debian13)")
    p_cos.add_argument("--arm", action="append", required=True, help="Candidate OS as name=dir (repeatable)")
    p_cos.add_argument("--sigma", type=float, default=2.0, help="Combined-sigma threshold (default: 2.0)")
    p_cos.add_argument("--markdown", action="store_true", help="Emit Markdown instead of JSON")
    p_cos.add_argument("--title", default="SmoothLLM Multi-OS Benchmark Comparison")
    p_cos.add_argument("--output", "-o", help="Write output to file instead of stdout")
    p_cos.set_defaults(func=_cmd_compare_os)

    p_mon = sub.add_parser("monitor", help="Sample thermal and GPU power telemetry (standalone or wrapping a command)")
    p_mon.add_argument("--interval", type=float, default=1.0, help="Sampling interval in seconds (default: 1.0)")
    p_mon.add_argument("--samples", type=int, default=10, help="Max sample count (default: 10)")
    p_mon.add_argument("--max-temp-c", type=float, default=95.0, help="Thermal excursion threshold in C (default: 95.0)")
    p_mon.add_argument("--output", "-o", help="Write JSON telemetry to file instead of stdout")
    p_mon.add_argument("command_args", nargs=argparse.REMAINDER, help="Optional command to wrap (after --)")
    p_mon.set_defaults(func=_cmd_monitor)

    p_srv = sub.add_parser("serve", help="Measure TTFT and p50/p95/p99 inter-token latency against an OpenAI-compatible server")
    p_srv.add_argument("--url", default="http://127.0.0.1:8080/v1/chat/completions", help="Streaming chat completions URL")
    p_srv.add_argument("--model", required=True, help="Model name expected by server")
    p_srv.add_argument("--prompt", default="Explain NUMA locality in two sentences.")
    p_srv.add_argument("--max-tokens", type=int, default=64)
    p_srv.add_argument("--requests", type=int, default=10)
    p_srv.add_argument("--concurrency", type=int, default=1)
    p_srv.add_argument("--warmup", type=int, default=1)
    p_srv.add_argument("--seed", type=int, default=42)
    p_srv.add_argument("--output", "-o", help="Write JSON results to file instead of stdout")
    p_srv.set_defaults(func=_cmd_serve)

    p_csrv = sub.add_parser("compare-serve", help="Compare two `smoothllm-bench serve` JSON outputs")
    p_csrv.add_argument("baseline", help="Path to baseline serving JSON")
    p_csrv.add_argument("candidate", help="Path to candidate serving JSON")
    p_csrv.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_csrv.set_defaults(func=_cmd_compare_serve)

    p_lt = sub.add_parser("load-time", help="Measure model file sequential/mmap read speed and page faults")
    p_lt.add_argument("file", help="Path to model file")
    p_lt.add_argument("--mode", choices=("read", "mmap", "both"), default="both")
    p_lt.add_argument("-r", "--repeats", type=int, default=3)
    p_lt.add_argument("--output", "-o", help="Write JSON output to file instead of stdout")
    p_lt.set_defaults(func=_cmd_load_time)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
