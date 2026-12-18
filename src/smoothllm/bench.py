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
from smoothllm.gpu_power import (
    DEFAULT_GPU_CAP_STATE_PATH,
    GpuPowerSampler,
    apply_gpu_power_caps,
    probe_gpu_power_caps,
    restore_gpu_power_caps,
)
from smoothllm.system import check_host_idle, collect_system_report


_SHARD_RE = re.compile(r"^(?P<prefix>.+)-(?P<idx>\d{5})-of-(?P<total>\d{5})(?P<ext>\.[^.]+)$")


def resolve_model_shards(model_path: Path) -> list[Path]:
    """Return ordered shard paths if model_path is a multi-shard GGUF, else [model_path]."""
    resolved = model_path.resolve()
    match = _SHARD_RE.match(resolved.name)
    if not match:
        return [resolved]
    prefix = match.group("prefix")
    total = int(match.group("total"))
    ext = match.group("ext")
    shards: list[Path] = []
    for idx in range(1, total + 1):
        cand = resolved.parent / f"{prefix}-{idx:05d}-of-{total:05d}{ext}"
        if cand.is_file():
            shards.append(cand)
    return shards if shards else [resolved]


def hash_model_files(model_path: Path) -> dict[str, Any]:
    """Compute ordered per-shard and aggregate SHA-256 digests for a model file or shard set."""
    shards = resolve_model_shards(model_path)
    shard_records: list[dict[str, Any]] = []
    total_bytes = 0
    agg = hashlib.sha256()
    for shard in shards:
        size = shard.stat().st_size
        digest = sha256_file(shard)
        total_bytes += size
        agg.update(f"{shard.name}:{digest}\n".encode("utf-8"))
        shard_records.append(
            {
                "path": str(shard),
                "size_bytes": size,
                "sha256": digest,
            }
        )
    primary_sha = shard_records[0]["sha256"] if len(shard_records) == 1 else agg.hexdigest()
    return {
        "path": str(model_path.resolve()),
        "size_bytes": total_bytes,
        "sha256": primary_sha,
        "shard_count": len(shard_records),
        "shards": shard_records,
    }


def translate_bench_extra_to_cli_args(extra_args: list[str] | None) -> list[str]:
    """Map llama-bench device/placement flags to compatible llama-cli flags for the greedy gate."""
    if not extra_args:
        return []
    value_flags = {
        "-ngl": "-ngl",
        "--n-gpu-layers": "-ngl",
        "-dev": "-dev",
        "--device": "-dev",
        "-sm": "-sm",
        "--split-mode": "-sm",
        "-ts": "-ts",
        "--tensor-split": "-ts",
        "-mg": "-mg",
        "--main-gpu": "-mg",
        "-t": "-t",
        "--threads": "-t",
    }
    out: list[str] = []
    i = 0
    while i < len(extra_args):
        tok = extra_args[i]
        if tok in value_flags and i + 1 < len(extra_args):
            out.extend([value_flags[tok], extra_args[i + 1]])
            i += 2
            continue
        if "=" in tok:
            flag, val = tok.split("=", 1)
            if flag in value_flags:
                out.extend([value_flags[flag], val])
                i += 1
                continue
            if flag in ("-mmp", "--mmap") and val in ("0", "false", "False"):
                out.append("--no-mmap")
                i += 1
                continue
        if tok in ("-mmp", "--mmap") and i + 1 < len(extra_args):
            if extra_args[i + 1] in ("0", "false", "False"):
                out.append("--no-mmap")
            i += 2
            continue
        if tok in ("--no-mmap", "--mlock"):
            out.append(tok)
        i += 1
    return out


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
    precomputed_model_info: dict[str, Any] | None = None,
    precomputed_binary_info: dict[str, Any] | None = None,
    gpu_power_caps: dict[str, float] | None = None,
    sample_power: bool = True,
    sample_interval_s: float = 0.5,
    system_root: Path = Path("/"),
) -> dict[str, Any]:
    """Execute llama-bench with full system manifest, idle check, and optional GPU power cap & telemetry."""
    bench_bin = shutil.which(llama_bench) or llama_bench
    bench_path = Path(bench_bin)
    if not bench_path.is_file():
        raise FileNotFoundError(f"llama-bench binary not found: {llama_bench}")
    if not model_path.is_file():
        raise FileNotFoundError(f"Model file not found: {model_path}")

    system_report = collect_system_report(root=system_root)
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

    cap_state_path = (
        DEFAULT_GPU_CAP_STATE_PATH
        if system_root == Path("/")
        else system_root / "run/smoothllm/gpu-power-cap-state.json"
    )
    applied_caps_res: dict[str, Any] | None = None
    power_telemetry: dict[str, Any] | None = None
    if gpu_power_caps:
        applied_caps_res = apply_gpu_power_caps(
            gpu_power_caps,
            root=system_root,
            state_path=cap_state_path,
        )
        if not applied_caps_res.get("ok"):
            raise RuntimeError(
                f"Failed to apply GPU power caps: {applied_caps_res.get('errors') or applied_caps_res}"
            )

    try:
        active_caps_snapshot = probe_gpu_power_caps(root=system_root)
        sampler = GpuPowerSampler(interval_s=sample_interval_s, root=system_root) if sample_power else None
        if sampler is not None:
            sampler.start()
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        finally:
            if sampler is not None:
                power_telemetry = sampler.stop()
        if proc.returncode != 0:
            raise RuntimeError(
                f"llama-bench exited with {proc.returncode}: {proc.stderr.strip()}"
            )
    finally:
        if gpu_power_caps:
            restore_gpu_power_caps(root=system_root, state_path=cap_state_path)

    results = parse_llama_bench_json(proc.stdout)
    avg_w = ((power_telemetry or {}).get("total_power_w") or {}).get("mean")
    if avg_w and avg_w > 0:
        for row in results:
            row["avg_power_w"] = avg_w
            row["tok_per_joule"] = round(float(row["avg_ts"]) / float(avg_w), 4)

    binary_info = precomputed_binary_info or {
        "path": str(bench_path.resolve()),
        "sha256": sha256_file(bench_path),
    }
    model_info = precomputed_model_info or hash_model_files(model_path)
    return {
        "schema_version": 2,
        "tool_version": __version__,
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "host_idle": is_idle,
        "idle_warnings": idle_reasons,
        "command": cmd,
        "binary": binary_info,
        "model": model_info,
        "system": system_report,
        "gpu_power_caps": {
            "requested": dict(gpu_power_caps) if gpu_power_caps else None,
            "active_caps_w": {
                str(d["device_id"]): d.get("current_cap_w")
                for d in active_caps_snapshot
                if d.get("current_cap_w") is not None
            },
        },
        "power_telemetry": power_telemetry,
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

    bench_bin = shutil.which(llama_bench) or llama_bench
    bench_path = Path(bench_bin)
    if not bench_path.is_file():
        raise FileNotFoundError(f"llama-bench binary not found: {llama_bench}")
    if not model_path.is_file():
        raise FileNotFoundError(f"Model file not found: {model_path}")

    # Hash binary and all model shards once up front so hashing never runs between cases
    precomputed_binary_info = {
        "path": str(bench_path.resolve()),
        "sha256": sha256_file(bench_path),
    }
    precomputed_model_info = hash_model_files(model_path)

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
            precomputed_model_info=precomputed_model_info,
            precomputed_binary_info=precomputed_binary_info,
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
        "schema_version": 2,
        "suite_id": suite["suite_id"],
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "model_path": str(model_path.resolve()),
        "model": precomputed_model_info,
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
    n_threads: int = 0
    n_batch: int = 0
    n_gpu_layers: int = 0
    backends: str = ""
    gpu_info: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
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
        if self.n_threads or self.n_batch or self.n_gpu_layers or self.backends or self.gpu_info:
            out["config"] = {
                "backends": self.backends,
                "gpu_info": self.gpu_info,
                "n_gpu_layers": self.n_gpu_layers,
                "n_batch": self.n_batch,
                "n_threads": self.n_threads,
            }
        return out


def _row_match_key(row: dict[str, Any]) -> tuple[str, str, str, int, int, int]:
    return (
        str(row.get("test", "")),
        str(row.get("backends", "")),
        str(row.get("gpu_info", "")),
        int(row.get("n_gpu_layers", 0)),
        int(row.get("n_batch", 0)),
        int(row.get("n_threads", 0)),
    )


def _format_row_key(key: tuple[str, str, str, int, int, int]) -> str:
    test_name, backends, gpu_info, ngl, n_batch, n_threads = key
    parts = [test_name]
    if backends:
        parts.append(f"backends={backends}")
    if gpu_info:
        parts.append(f"gpu={gpu_info}")
    if ngl:
        parts.append(f"ngl={ngl}")
    if n_batch:
        parts.append(f"batch={n_batch}")
    if n_threads:
        parts.append(f"threads={n_threads}")
    return " ".join(parts)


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

    b_groups: dict[tuple[str, str, str, int, int, int], list[dict[str, Any]]] = {}
    for row in baseline.get("results", []):
        b_groups.setdefault(_row_match_key(row), []).append(row)

    c_groups: dict[tuple[str, str, str, int, int, int], list[dict[str, Any]]] = {}
    for row in candidate.get("results", []):
        c_groups.setdefault(_row_match_key(row), []).append(row)

    all_keys = sorted(set(b_groups) | set(c_groups))
    comparisons: list[MetricComparison] = []
    for key in all_keys:
        b_rows = b_groups.get(key, [])
        c_rows = c_groups.get(key, [])
        label = _format_row_key(key)
        if len(b_rows) > 1 or len(c_rows) > 1:
            warnings.append(
                f"ambiguous duplicate rows for {label}: "
                f"baseline={len(b_rows)}, candidate={len(c_rows)}"
            )
            continue
        if not b_rows:
            warnings.append(f"missing baseline row for {label}")
            continue
        if not c_rows:
            warnings.append(f"missing candidate row for {label}")
            continue

        br = b_rows[0]
        cr = c_rows[0]
        test_name, backends, gpu_info, ngl, n_batch, n_threads = key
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
                n_threads=n_threads,
                n_batch=n_batch,
                n_gpu_layers=ngl,
                backends=backends,
                gpu_info=gpu_info,
            )
        )

    return {
        "schema_version": 2,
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
