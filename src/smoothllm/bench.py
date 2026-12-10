"""Reproducible llama.cpp qualification and variance-aware A/B comparison."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import re
import shutil
import statistics
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smoothllm import __version__
from smoothllm.system import check_host_idle, collect_system_report


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


_LLAMA_PERF_LINE_RE = re.compile(r"^\[\s*Prompt:\s*[\d.]+\s*t/s\s*\|\s*Generation:\s*[\d.]+\s*t/s\s*\]$")


def _normalize_llama_cli_output(stdout: str) -> str:
    """Strip non-deterministic spinner and tok/s timing lines from llama-cli stdout."""
    lines: list[str] = []
    for raw_line in stdout.splitlines():
        if raw_line.startswith("Loading model...") or "\x08" in raw_line:
            continue
        if _LLAMA_PERF_LINE_RE.match(raw_line.strip()):
            continue
        lines.append(raw_line)
    return "\n".join(lines).strip()


def run_correctness_gate(
    llama_cli: str,
    model_path: Path,
    prompt: str = "The capital of France is",
    n_predict: int = 16,
    seed: int = 42,
    repeats: int = 3,
    extra_args: list[str] | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Run greedy inference repeats and verify bit-identical output across runs."""
    outputs: list[str] = []
    digests: list[str] = []
    cmd_base = [
        llama_cli,
        "-m",
        str(model_path),
        "-p",
        prompt,
        "-n",
        str(n_predict),
        "--temp",
        "0",
        "--seed",
        str(seed),
        "--no-display-prompt",
    ]
    if extra_args:
        cmd_base.extend(extra_args)

    for _ in range(repeats):
        proc = subprocess.run(
            cmd_base,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            return {
                "passed": False,
                "error": f"llama-cli exited with {proc.returncode}: {proc.stderr.strip()}",
                "command": cmd_base,
                "repeats": repeats,
            }
        text = _normalize_llama_cli_output(proc.stdout)
        outputs.append(text)
        digests.append(hashlib.sha256(text.encode("utf-8")).hexdigest())

    unique_digests = set(digests)
    return {
        "passed": len(unique_digests) == 1 and bool(outputs[0]),
        "deterministic": len(unique_digests) == 1,
        "repeats": repeats,
        "output_sha256": digests[0] if digests else None,
        "sample_output": outputs[0] if outputs else "",
        "command": cmd_base,
    }


def parse_llama_bench_json(raw_json: str) -> list[dict[str, Any]]:
    """Parse llama-bench `-o json` output into normalized metric records."""
    rows = json.loads(raw_json)
    if not isinstance(rows, list):
        raise ValueError("Expected JSON array from llama-bench")

    normalized: list[dict[str, Any]] = []
    for row in rows:
        n_prompt = int(row.get("n_prompt", 0))
        n_gen = int(row.get("n_gen", 0))
        if n_prompt > 0 and n_gen == 0:
            test_name = f"pp{n_prompt}"
        elif n_gen > 0 and n_prompt == 0:
            test_name = f"tg{n_gen}"
        else:
            test_name = f"pp{n_prompt}_tg{n_gen}"

        samples = row.get("samples_ts") or []
        avg_ts = float(row.get("avg_ts", 0.0))
        stddev_ts = float(row.get("stddev_ts", 0.0))
        if samples and stddev_ts == 0.0 and len(samples) > 1:
            stddev_ts = statistics.stdev(samples)

        normalized.append(
            {
                "test": test_name,
                "n_prompt": n_prompt,
                "n_gen": n_gen,
                "n_batch": int(row.get("n_batch", 0)),
                "n_threads": int(row.get("n_threads", 0)),
                "n_gpu_layers": int(row.get("n_gpu_layers", 0)),
                "avg_ts": avg_ts,
                "stddev_ts": stddev_ts,
                "min_ts": min(samples) if samples else avg_ts,
                "max_ts": max(samples) if samples else avg_ts,
                "samples_ts": samples,
                "build_commit": row.get("build_commit", ""),
                "backends": row.get("backends", ""),
                "gpu_info": row.get("gpu_info", ""),
            }
        )
    return normalized


def run_llama_bench(
    llama_bench: str,
    model_path: Path,
    prompt_tokens: int = 512,
    gen_tokens: int = 128,
    repeats: int = 5,
    extra_args: list[str] | None = None,
    require_idle: bool = False,
    timeout: float = 600.0,
) -> dict[str, Any]:
    """Execute llama-bench with full system manifest and idle verification."""
    bench_bin = shutil.which(llama_bench) or llama_bench
    bench_path = Path(bench_bin)
    if not bench_path.is_file():
        raise FileNotFoundError(f"llama-bench binary not found: {llama_bench}")
    if not model_path.is_file():
        raise FileNotFoundError(f"Model file not found: {model_path}")

    system_report = collect_system_report()
    is_idle, idle_reasons = check_host_idle(system_report)
    if require_idle and not is_idle:
        raise RuntimeError(f"Host is not idle: {'; '.join(idle_reasons)}")

    cmd = [
        str(bench_path),
        "-m",
        str(model_path),
        "-p",
        str(prompt_tokens),
        "-n",
        str(gen_tokens),
        "-r",
        str(repeats),
        "-o",
        "json",
    ]
    if extra_args:
        cmd.extend(extra_args)

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"llama-bench exited with {proc.returncode}: {proc.stderr.strip()}"
        )

    results = parse_llama_bench_json(proc.stdout)
    return {
        "schema_version": 1,
        "tool_version": __version__,
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "host_idle": is_idle,
        "idle_warnings": idle_reasons,
        "command": cmd,
        "binary": {
            "path": str(bench_path.resolve()),
            "sha256": sha256_file(bench_path),
        },
        "model": {
            "path": str(model_path.resolve()),
            "size_bytes": model_path.stat().st_size,
            "sha256": sha256_file(model_path),
        },
        "system": system_report,
        "results": results,
    }


def load_suite(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "suite_id" not in data or not isinstance(data.get("cases"), list):
        raise ValueError(f"Invalid SmoothLLM benchmark suite: {path}")
    return data


def run_benchmark_suite(
    suite_path: Path,
    llama_bench: str,
    model_path: Path,
    output_dir: Path,
    require_idle: bool = False,
    repeats_override: int | None = None,
) -> dict[str, Any]:
    """Run all cases in a declarative benchmark suite and save per-case + summary JSON."""
    suite = load_suite(suite_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    default_repeats = repeats_override or int(suite.get("repeats", 5))
    case_summaries: list[dict[str, Any]] = []

    for case in suite["cases"]:
        case_id = case["id"]
        report = run_llama_bench(
            llama_bench=llama_bench,
            model_path=model_path,
            prompt_tokens=int(case.get("prompt_tokens", 512)),
            gen_tokens=int(case.get("gen_tokens", 128)),
            repeats=int(case.get("repeats", default_repeats)),
            extra_args=list(case.get("extra_args", [])),
            require_idle=require_idle,
        )
        case_file = output_dir / f"{case_id}.json"
        case_file.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        case_summaries.append(
            {
                "id": case_id,
                "description": case.get("description", ""),
                "output_file": case_file.name,
                "result_count": len(report.get("results", [])),
            }
        )

    summary = {
        "schema_version": 1,
        "suite_id": suite["suite_id"],
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "model_path": str(model_path.resolve()),
        "cases": case_summaries,
    }
    (output_dir / "suite-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


@dataclass
class MetricComparison:
    test: str
    baseline_avg_ts: float
    baseline_sd: float
    candidate_avg_ts: float
    candidate_sd: float
    delta_ts: float
    delta_pct: float
    combined_sd: float
    verdict: str  # "improved", "regressed", "within_noise"

    def to_dict(self) -> dict[str, Any]:
        return {
            "test": self.test,
            "baseline_avg_ts": round(self.baseline_avg_ts, 3),
            "baseline_sd": round(self.baseline_sd, 3),
            "candidate_avg_ts": round(self.candidate_avg_ts, 3),
            "candidate_sd": round(self.candidate_sd, 3),
            "delta_ts": round(self.delta_ts, 3),
            "delta_pct": round(self.delta_pct, 2),
            "combined_sd": round(self.combined_sd, 3),
            "verdict": self.verdict,
        }


def compare_runs(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    sigma_threshold: float = 2.0,
) -> dict[str, Any]:
    """Compare baseline and candidate benchmark runs against run-to-run variance."""
    warnings: list[str] = []
    b_model = baseline.get("model", {}).get("sha256")
    c_model = candidate.get("model", {}).get("sha256")
    if b_model != c_model:
        warnings.append(f"model SHA-256 mismatch: baseline={b_model}, candidate={c_model}")

    b_bin = baseline.get("binary", {}).get("sha256")
    c_bin = candidate.get("binary", {}).get("sha256")
    if b_bin and c_bin and b_bin != c_bin:
        warnings.append("llama-bench binary SHA-256 differs between baseline and candidate")

    if not baseline.get("host_idle", True):
        warnings.append("baseline run was recorded on a non-idle host")
    if not candidate.get("host_idle", True):
        warnings.append("candidate run was recorded on a non-idle host")

    b_map = {r["test"]: r for r in baseline.get("results", [])}
    c_map = {r["test"]: r for r in candidate.get("results", [])}

    comparisons: list[MetricComparison] = []
    for test_name in sorted(set(b_map) & set(c_map)):
        br = b_map[test_name]
        cr = c_map[test_name]
        b_avg = float(br["avg_ts"])
        c_avg = float(cr["avg_ts"])
        b_sd = float(br.get("stddev_ts", 0.0))
        c_sd = float(cr.get("stddev_ts", 0.0))
        delta = c_avg - b_avg
        delta_pct = (delta / b_avg * 100.0) if b_avg > 0 else 0.0
        combined_sd = math.hypot(b_sd, c_sd)
        threshold = sigma_threshold * combined_sd

        if combined_sd == 0.0:
            if delta > 0:
                verdict = "improved"
            elif delta < 0:
                verdict = "regressed"
            else:
                verdict = "within_noise"
        elif delta > threshold:
            verdict = "improved"
        elif delta < -threshold:
            verdict = "regressed"
        else:
            verdict = "within_noise"

        comparisons.append(
            MetricComparison(
                test=test_name,
                baseline_avg_ts=b_avg,
                baseline_sd=b_sd,
                candidate_avg_ts=c_avg,
                candidate_sd=c_sd,
                delta_ts=delta,
                delta_pct=delta_pct,
                combined_sd=combined_sd,
                verdict=verdict,
            )
        )

    return {
        "schema_version": 1,
        "sigma_threshold": sigma_threshold,
        "valid_controlled_comparison": len(warnings) == 0,
        "warnings": warnings,
        "baseline_kernel": baseline.get("system", {}).get("kernel", {}).get("release"),
        "candidate_kernel": candidate.get("system", {}).get("kernel", {}).get("release"),
        "comparisons": [c.to_dict() for c in comparisons],
    }


def render_comparison_markdown(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    sigma_threshold: float = 2.0,
    title: str = "SmoothLLM Controlled Benchmark Comparison",
) -> str:
    """Render a publication-ready Markdown comparison report following docs/BENCHMARKS.md."""
    diff = compare_runs(baseline, candidate, sigma_threshold=sigma_threshold)
    b_sys = baseline.get("system", {})
    c_sys = candidate.get("system", {})
    b_os = b_sys.get("os", {}).get("pretty_name", "unknown")
    c_os = c_sys.get("os", {}).get("pretty_name", "unknown")
    b_kern = diff.get("baseline_kernel") or "unknown"
    c_kern = diff.get("candidate_kernel") or "unknown"
    b_cpu = b_sys.get("cpu", {}).get("model_name", "unknown")
    model_sha = (baseline.get("model", {}).get("sha256") or "unknown")[:16]
    bin_sha = (baseline.get("binary", {}).get("sha256") or "unknown")[:16]

    lines = [
        f"# {title}",
        "",
        f"- **Controlled comparison valid:** {'yes' if diff['valid_controlled_comparison'] else 'NO (see warnings)'}",
        f"- **Variance threshold:** {sigma_threshold:.1f}σ combined run-to-run standard deviation",
        f"- **CPU:** {b_cpu}",
        f"- **Model SHA-256 (prefix):** `{model_sha}`",
        f"- **llama-bench SHA-256 (prefix):** `{bin_sha}`",
        "",
        "## Environments",
        "",
        "| Arm | OS | Kernel | Host Idle |",
        "|---|---|---|---|",
        f"| Baseline | {b_os} | `{b_kern}` | {baseline.get('host_idle', 'unknown')} |",
        f"| Candidate | {c_os} | `{c_kern}` | {candidate.get('host_idle', 'unknown')} |",
        "",
    ]

    if diff["warnings"]:
        lines.append("## Control Warnings")
        lines.append("")
        for warn in diff["warnings"]:
            lines.append(f"- **Warning:** {warn}")
        lines.append("")

    lines.extend(
        [
            "## Results",
            "",
            "| Test | Baseline (t/s) | Candidate (t/s) | Delta | Combined σ | Verdict |",
            "|---|---:|---:|---:|---:|---|",
        ]
    )
    for row in diff["comparisons"]:
        lines.append(
            f"| `{row['test']}` | "
            f"{row['baseline_avg_ts']:.2f} ± {row['baseline_sd']:.2f} | "
            f"{row['candidate_avg_ts']:.2f} ± {row['candidate_sd']:.2f} | "
            f"{row['delta_pct']:+.2f}% | "
            f"{row['combined_sd']:.2f} | "
            f"**{row['verdict']}** |"
        )
    lines.append("")
    return "\n".join(lines)


def compare_suites(
    baseline_dir: Path,
    candidate_dir: Path,
    sigma_threshold: float = 2.0,
) -> dict[str, Any]:
    """Compare all matching case JSON files between two benchmark suite output directories."""
    b_files = {
        p.stem: p
        for p in sorted(baseline_dir.glob("*.json"))
        if p.name != "suite-summary.json"
    }
    c_files = {
        p.stem: p
        for p in sorted(candidate_dir.glob("*.json"))
        if p.name != "suite-summary.json"
    }
    common = sorted(set(b_files) & set(c_files))
    missing_in_candidate = sorted(set(b_files) - set(c_files))
    missing_in_baseline = sorted(set(c_files) - set(b_files))

    cases: list[dict[str, Any]] = []
    all_valid = len(common) > 0 and not missing_in_candidate and not missing_in_baseline
    for case_id in common:
        b_data = json.loads(b_files[case_id].read_text(encoding="utf-8"))
        c_data = json.loads(c_files[case_id].read_text(encoding="utf-8"))
        diff = compare_runs(b_data, c_data, sigma_threshold=sigma_threshold)
        if not diff["valid_controlled_comparison"]:
            all_valid = False
        cases.append({"case_id": case_id, **diff})

    return {
        "schema_version": 1,
        "sigma_threshold": sigma_threshold,
        "valid_controlled_comparison": all_valid,
        "missing_in_candidate": missing_in_candidate,
        "missing_in_baseline": missing_in_baseline,
        "cases": cases,
    }


def render_suite_comparison_markdown(
    baseline_dir: Path,
    candidate_dir: Path,
    sigma_threshold: float = 2.0,
    title: str = "SmoothLLM Suite Comparison",
) -> str:
    """Render a multi-case Markdown comparison report across two suite directories."""
    suite_diff = compare_suites(baseline_dir, candidate_dir, sigma_threshold=sigma_threshold)
    lines = [
        f"# {title}",
        "",
        f"- **All cases valid controlled comparisons:** {'yes' if suite_diff['valid_controlled_comparison'] else 'NO'}",
        f"- **Variance threshold:** {sigma_threshold:.1f}σ",
        "",
    ]
    if suite_diff["missing_in_candidate"]:
        lines.append(
            f"- **Missing in candidate:** {', '.join(suite_diff['missing_in_candidate'])}"
        )
    if suite_diff["missing_in_baseline"]:
        lines.append(
            f"- **Missing in baseline:** {', '.join(suite_diff['missing_in_baseline'])}"
        )
    if suite_diff["missing_in_candidate"] or suite_diff["missing_in_baseline"]:
        lines.append("")

    for case in suite_diff["cases"]:
        lines.append(
            f"## Case `{case['case_id']}` "
            f"(`{case.get('baseline_kernel')}` -> `{case.get('candidate_kernel')}`)"
        )
        lines.append("")
        for warn in case.get("warnings", []):
            lines.append(f"- **Warning:** {warn}")
        if case.get("warnings"):
            lines.append("")
        lines.extend(
            [
                "| Test | Baseline (t/s) | Candidate (t/s) | Delta | Combined σ | Verdict |",
                "|---|---:|---:|---:|---:|---|",
            ]
        )
        for row in case.get("comparisons", []):
            lines.append(
                f"| `{row['test']}` | "
                f"{row['baseline_avg_ts']:.2f} ± {row['baseline_sd']:.2f} | "
                f"{row['candidate_avg_ts']:.2f} ± {row['candidate_sd']:.2f} | "
                f"{row['delta_pct']:+.2f}% | "
                f"{row['combined_sd']:.2f} | "
                f"**{row['verdict']}** |"
            )
        lines.append("")

    return "\n".join(lines)


def compare_os_matrix(
    baseline_name: str,
    baseline_dir: Path,
    arms: dict[str, Path],
    sigma_threshold: float = 2.0,
) -> dict[str, Any]:
    """Compare multiple OS arms (e.g. Ubuntu, CachyOS, SmoothLLM) against one baseline OS."""
    arm_results: dict[str, Any] = {}
    all_valid = True
    for arm_name, arm_dir in sorted(arms.items()):
        diff = compare_suites(baseline_dir, arm_dir, sigma_threshold=sigma_threshold)
        arm_results[arm_name] = diff
        if not diff["valid_controlled_comparison"]:
            all_valid = False

    return {
        "schema_version": 1,
        "baseline_name": baseline_name,
        "sigma_threshold": sigma_threshold,
        "valid_controlled_comparison": all_valid and len(arm_results) > 0,
        "arms": arm_results,
    }


def render_os_matrix_markdown(
    baseline_name: str,
    baseline_dir: Path,
    arms: dict[str, Path],
    sigma_threshold: float = 2.0,
    title: str = "SmoothLLM Multi-OS Benchmark Comparison",
) -> str:
    """Render a side-by-side multi-OS Markdown table across all shared cases and tests."""
    matrix = compare_os_matrix(
        baseline_name=baseline_name,
        baseline_dir=baseline_dir,
        arms=arms,
        sigma_threshold=sigma_threshold,
    )
    arm_names = sorted(matrix["arms"].keys())
    lines = [
        f"# {title}",
        "",
        f"- **Baseline:** `{baseline_name}`",
        f"- **Candidate arms:** {', '.join(f'`{a}`' for a in arm_names)}",
        f"- **All arms valid controlled comparisons:** {'yes' if matrix['valid_controlled_comparison'] else 'NO'}",
        f"- **Variance threshold:** {sigma_threshold:.1f}σ",
        "",
    ]

    # Collect all case IDs present across arms
    case_ids: list[str] = []
    for arm_name in arm_names:
        for case in matrix["arms"][arm_name]["cases"]:
            if case["case_id"] not in case_ids:
                case_ids.append(case["case_id"])

    for case_id in sorted(case_ids):
        lines.append(f"## Case `{case_id}`")
        lines.append("")
        header = f"| Test | {baseline_name} (t/s) | " + " | ".join(f"{a} (t/s, Δ%)" for a in arm_names) + " |"
        sep = "|---|---:|" + "|".join("---:" for _ in arm_names) + "|"
        lines.extend([header, sep])

        # Gather test names for this case
        tests_seen: list[str] = []
        arm_case_map: dict[str, dict[str, dict[str, Any]]] = {}
        for arm_name in arm_names:
            arm_case_map[arm_name] = {}
            for case in matrix["arms"][arm_name]["cases"]:
                if case["case_id"] == case_id:
                    for row in case.get("comparisons", []):
                        arm_case_map[arm_name][row["test"]] = row
                        if row["test"] not in tests_seen:
                            tests_seen.append(row["test"])

        for test_name in sorted(tests_seen):
            base_cell = "—"
            for arm_name in arm_names:
                row = arm_case_map[arm_name].get(test_name)
                if row:
                    base_cell = f"{row['baseline_avg_ts']:.2f} ± {row['baseline_sd']:.2f}"
                    break
            arm_cells: list[str] = []
            for arm_name in arm_names:
                row = arm_case_map[arm_name].get(test_name)
                if not row:
                    arm_cells.append("—")
                else:
                    arm_cells.append(
                        f"{row['candidate_avg_ts']:.2f} ± {row['candidate_sd']:.2f} "
                        f"({row['delta_pct']:+.2f}%, **{row['verdict']}**)"
                    )
            lines.append(f"| `{test_name}` | {base_cell} | " + " | ".join(arm_cells) + " |")
        lines.append("")

    return "\n".join(lines)
