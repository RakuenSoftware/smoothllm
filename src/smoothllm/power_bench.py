"""Direct GPU wattage-cap benchmarking and A/B power-efficiency sweep runner.

Supports sweeping one or more per-GPU wattage cap profiles (e.g. `stock`,
`gfx1100=210`, `gfx1100=210,gfx906=170`) against either:
  - offline `llama-bench` (`mode="llama_bench"`), or
  - a live OpenAI-compatible inference server (`mode="managed"`, e.g. Radiance, vLLM, llama-server).

For every profile, captures verified per-GPU caps, continuously samples GPU power draw (W)
and temperatures (°C), computes throughput (tok/s), latency, and efficiency (tok/J),
and compares each capped profile against the baseline. Always restores original GPU caps
in a `finally:` block unless `keep_last=True`.
"""

from __future__ import annotations

import datetime as _dt
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

from smoothllm import __version__
from smoothllm.bench import run_llama_bench
from smoothllm.gpu_power import (
    DEFAULT_GPU_CAP_STATE_PATH,
    GpuPowerSampler,
    _default_cmd_runner,
    apply_gpu_power_caps,
    parse_gpu_cap_specs,
    probe_gpu_power_caps,
    restore_gpu_power_caps,
)
from smoothllm.managed_bench import run_managed_benchmark

_PCI_DOMAIN_PREFIX_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:")


def parse_cap_profile(spec: str) -> dict[str, Any]:
    """Parse a power-sweep profile spec such as 'stock', 'gfx1100=210,gfx906=170', or 'eco:gfx1100=210'."""
    raw = spec.strip()
    if not raw:
        raise ValueError("Empty power-cap profile specification")

    low = raw.lower()
    if low in {"stock", "default"}:
        return {"label": low, "mode": "default", "caps": {}}
    if low == "current":
        return {"label": "current", "mode": "current", "caps": {}}

    label = raw
    cap_expr = raw
    # Allow optional friendly name prefix like "eco:gfx1100=210,gfx906=170"
    # without colliding with PCI BDFs like "0000:03:00.0=210".
    if ":" in raw and not _PCI_DOMAIN_PREFIX_RE.match(raw):
        prefix, rest = raw.split(":", 1)
        if prefix.strip() and "=" not in prefix and "=" in rest:
            label = prefix.strip()
            cap_expr = rest.strip()

    caps = parse_gpu_cap_specs([cap_expr])
    if not caps:
        raise ValueError(f"No GPU caps parsed from profile {spec!r}")
    return {"label": label, "mode": "set", "caps": caps}


def _pct_delta(base: float | None, cand: float | None) -> float | None:
    if base is None or cand is None or base == 0:
        return None
    return round(((cand - base) / base) * 100.0, 2)


def _extract_primary_metrics(mode: str, bench_result: dict[str, Any], power_summary: dict[str, Any] | None) -> dict[str, Any]:
    """Extract normalized throughput, latency, power, temperature, and tok/J efficiency."""
    total_power = (power_summary or {}).get("total_power_w") or {}
    avg_w = total_power.get("mean")
    max_w = total_power.get("max")
    min_w = total_power.get("min")

    per_gpu_temps = (power_summary or {}).get("per_gpu_max_temp_c") or {}
    max_temp_c = (
        max((float(v["max"]) for v in per_gpu_temps.values() if v.get("max") is not None), default=None)
        if per_gpu_temps
        else None
    )

    if mode == "llama_bench":
        rows = bench_result.get("results") or []
        tg_row = next((r for r in rows if str(r.get("test", "")).startswith("tg")), None)
        pp_row = next((r for r in rows if str(r.get("test", "")).startswith("pp") and "_tg" not in str(r.get("test", ""))), None)
        decode_ts = float(tg_row["avg_ts"]) if tg_row else None
        decode_sd = float(tg_row.get("stddev_ts", 0.0)) if tg_row else None
        prefill_ts = float(pp_row["avg_ts"]) if pp_row else None
        prefill_sd = float(pp_row.get("stddev_ts", 0.0)) if pp_row else None
        primary_ts = decode_ts if decode_ts is not None else prefill_ts
        tok_per_j = round(primary_ts / avg_w, 4) if (primary_ts is not None and avg_w and avg_w > 0) else None
        return {
            "decode_tok_s": round(decode_ts, 3) if decode_ts is not None else None,
            "decode_tok_s_sd": round(decode_sd, 3) if decode_sd is not None else None,
            "prefill_tok_s": round(prefill_ts, 3) if prefill_ts is not None else None,
            "prefill_tok_s_sd": round(prefill_sd, 3) if prefill_sd is not None else None,
            "ttft_p50_ms": None,
            "itl_p50_ms": None,
            "avg_power_w": avg_w,
            "min_power_w": min_w,
            "max_power_w": max_w,
            "max_temp_c": max_temp_c,
            "tok_per_joule": tok_per_j,
        }

    # mode == "managed"
    m = bench_result.get("metrics") or {}
    agg_ts = m.get("aggregate_decode_tok_s")
    per_stream_ts = m.get("decode_tok_s")
    decode_sd = m.get("decode_tok_s_sd")
    # Prefer sampler mean watts if present; fallback to managed_bench avg_power_watts
    if avg_w is None and m.get("avg_power_watts") is not None:
        avg_w = float(m["avg_power_watts"])
    primary_ts = float(agg_ts) if agg_ts is not None else (float(per_stream_ts) if per_stream_ts is not None else None)
    tok_per_j = round(primary_ts / avg_w, 4) if (primary_ts is not None and avg_w and avg_w > 0) else m.get("tok_per_joule")
    return {
        "decode_tok_s": round(float(per_stream_ts), 3) if per_stream_ts is not None else None,
        "aggregate_decode_tok_s": round(float(agg_ts), 3) if agg_ts is not None else None,
        "decode_tok_s_sd": round(float(decode_sd), 3) if decode_sd is not None else None,
        "prefill_tok_s": None,
        "prefill_tok_s_sd": None,
        "ttft_p50_ms": m.get("ttft_p50_ms"),
        "ttft_p99_ms": m.get("ttft_p99_ms"),
        "itl_p50_ms": m.get("itl_p50_ms"),
        "avg_power_w": avg_w,
        "min_power_w": min_w,
        "max_power_w": max_w,
        "max_temp_c": max_temp_c,
        "tok_per_joule": round(float(tok_per_j), 4) if tok_per_j is not None else None,
    }


def _sigma_verdict(
    base_val: float | None,
    base_sd: float | None,
    cand_val: float | None,
    cand_sd: float | None,
    sigma_threshold: float = 2.0,
) -> str:
    if base_val is None or cand_val is None:
        return "unknown"
    delta = cand_val - base_val
    combined_sd = math.sqrt((base_sd or 0.0) ** 2 + (cand_sd or 0.0) ** 2)
    if combined_sd == 0.0:
        if delta > 0:
            return "faster"
        if delta < 0:
            return "slower"
        return "unchanged"
    if abs(delta) >= sigma_threshold * combined_sd:
        return "faster" if delta > 0 else "slower"
    return "within_noise"


def run_power_cap_sweep(
    *,
    cap_specs: list[str],
    mode: str,
    # llama-bench parameters
    model_path: Path | None = None,
    llama_bench: str = "llama-bench",
    prompt_tokens: int = 512,
    gen_tokens: int = 128,
    repeats: int = 3,
    extra_args: list[str] | None = None,
    require_idle: bool = False,
    # managed / live server parameters
    endpoint_url: str | None = None,
    model_alias: str | None = None,
    engine: str = "radiance",
    profile_id: str = "short_ctx_single",
    suite_path: Path | None = None,
    concurrency_override: int | None = None,
    max_tokens_override: int | None = None,
    hardware_arch: str = "",
    # sweep control parameters
    settle_s: float = 1.0,
    sample_interval_s: float = 0.5,
    keep_last: bool = False,
    sigma_threshold: float = 2.0,
    root: Path = Path("/"),
    state_path: Path = DEFAULT_GPU_CAP_STATE_PATH,
    cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
) -> dict[str, Any]:
    """Run controlled benchmarks across multiple GPU wattage cap profiles and compare efficiency."""
    if mode not in {"llama_bench", "managed"}:
        raise ValueError(f"Unsupported power-sweep mode {mode!r}; expected 'llama_bench' or 'managed'")
    if not cap_specs:
        raise ValueError("At least one --caps profile must be provided (e.g. --caps stock --caps gfx1100=210)")
    if mode == "llama_bench" and model_path is None:
        raise ValueError("llama_bench mode requires --model pointing to a GGUF file")
    if mode == "managed" and (not endpoint_url or not model_alias):
        raise ValueError("managed mode requires --url and --model")

    profiles = [parse_cap_profile(spec) for spec in cap_specs]
    initial_devices = probe_gpu_power_caps(root=root, cmd_runner=cmd_runner)
    initial_caps = {
        str(d["device_id"]): float(d["current_cap_w"])
        for d in initial_devices
        if d.get("supported") and d.get("current_cap_w") is not None
    }

    runs: list[dict[str, Any]] = []
    restore_result: dict[str, Any] | None = None
    started_utc = _dt.datetime.now(_dt.timezone.utc).isoformat()

    try:
        for idx, prof in enumerate(profiles):
            cap_action: dict[str, Any]
            if prof["mode"] == "default":
                cap_action = restore_gpu_power_caps(
                    use_hardware_default=True,
                    root=root,
                    state_path=state_path,
                    cmd_runner=cmd_runner,
                )
            elif prof["mode"] == "current":
                cap_action = {"ok": True, "mode": "current", "unchanged": True}
            else:
                cap_action = apply_gpu_power_caps(
                    prof["caps"],
                    root=root,
                    state_path=state_path,
                    cmd_runner=cmd_runner,
                )

            if not cap_action.get("ok"):
                raise RuntimeError(
                    f"Failed to apply GPU power cap profile {prof['label']!r}: {cap_action.get('errors') or cap_action}"
                )

            if settle_s > 0 and prof["mode"] != "current":
                time.sleep(settle_s)

            active_devices = probe_gpu_power_caps(root=root, cmd_runner=cmd_runner)
            active_caps = {
                str(d["device_id"]): d.get("current_cap_w")
                for d in active_devices
                if d.get("current_cap_w") is not None
            }

            sampler = GpuPowerSampler(interval_s=sample_interval_s, root=root, cmd_runner=cmd_runner)
            sampler.start()
            try:
                if mode == "llama_bench":
                    bench_res = run_llama_bench(
                        llama_bench=llama_bench,
                        model_path=model_path,  # type: ignore[arg-type]
                        prompt_tokens=prompt_tokens,
                        gen_tokens=gen_tokens,
                        repeats=repeats,
                        extra_args=extra_args,
                        require_idle=require_idle,
                        sample_power=False,  # sampled by outer GpuPowerSampler
                        system_root=root,
                    )
                else:
                    bench_res = run_managed_benchmark(
                        engine=engine,
                        model_id=model_alias or "",
                        model_alias=model_alias or "",
                        endpoint_url=endpoint_url or "",
                        profile_id=profile_id,
                        suite_path=suite_path,
                        repeats_override=repeats,
                        concurrency_override=concurrency_override,
                        max_tokens_override=max_tokens_override,
                        hardware_arch=hardware_arch,
                        system_root=root,
                    )
            finally:
                power_summary = sampler.stop()

            summary = _extract_primary_metrics(mode, bench_res, power_summary)
            runs.append(
                {
                    "index": idx,
                    "label": prof["label"],
                    "profile_mode": prof["mode"],
                    "requested_caps_w": prof["caps"],
                    "active_caps_w": active_caps,
                    "cap_action": cap_action,
                    "summary": summary,
                    "power_telemetry": power_summary,
                    "benchmark": bench_res,
                }
            )
    finally:
        if not keep_last and initial_caps:
            try:
                restore_result = apply_gpu_power_caps(
                    initial_caps,
                    root=root,
                    state_path=None,
                    cmd_runner=cmd_runner,
                )
            except (ValueError, OSError) as exc:
                restore_result = {"ok": False, "error": str(exc)}
            try:
                state_path.unlink(missing_ok=True)
            except OSError:
                pass

    # Compute comparison rows against baseline (runs[0])
    comparisons: list[dict[str, Any]] = []
    if runs:
        base_summary = runs[0]["summary"]
        base_label = runs[0]["label"]
        base_ts_key = "aggregate_decode_tok_s" if mode == "managed" else "decode_tok_s"
        base_ts = base_summary.get(base_ts_key)
        base_sd = base_summary.get("decode_tok_s_sd")
        base_w = base_summary.get("avg_power_w")
        base_eff = base_summary.get("tok_per_joule")

        for run in runs:
            s = run["summary"]
            cand_ts = s.get(base_ts_key)
            cand_sd = s.get("decode_tok_s_sd")
            cand_w = s.get("avg_power_w")
            cand_eff = s.get("tok_per_joule")
            is_base = run["index"] == 0
            comparisons.append(
                {
                    "label": run["label"],
                    "is_baseline": is_base,
                    "active_caps_w": run["active_caps_w"],
                    "decode_tok_s": s.get("decode_tok_s"),
                    "aggregate_decode_tok_s": s.get("aggregate_decode_tok_s"),
                    "decode_tok_s_sd": cand_sd,
                    "prefill_tok_s": s.get("prefill_tok_s"),
                    "ttft_p50_ms": s.get("ttft_p50_ms"),
                    "itl_p50_ms": s.get("itl_p50_ms"),
                    "avg_power_w": cand_w,
                    "max_power_w": s.get("max_power_w"),
                    "max_temp_c": s.get("max_temp_c"),
                    "tok_per_joule": cand_eff,
                    "throughput_delta_pct": 0.0 if is_base else _pct_delta(base_ts, cand_ts),
                    "power_delta_pct": 0.0 if is_base else _pct_delta(base_w, cand_w),
                    "efficiency_delta_pct": 0.0 if is_base else _pct_delta(base_eff, cand_eff),
                    "verdict": "baseline"
                    if is_base
                    else _sigma_verdict(base_ts, base_sd, cand_ts, cand_sd, sigma_threshold=sigma_threshold),
                    "baseline_label": base_label,
                }
            )

    return {
        "schema_version": 1,
        "tool_version": __version__,
        "mode": mode,
        "started_utc": started_utc,
        "finished_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "sigma_threshold": sigma_threshold,
        "initial_caps_w": initial_caps,
        "restored_initial_caps": restore_result,
        "comparisons": comparisons,
        "runs": runs,
    }


def _fmt(val: float | None, decimals: int = 2, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:.{decimals}f}{suffix}"


def _fmt_delta(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:+.2f}%"


def render_power_sweep_markdown(
    report: dict[str, Any],
    title: str = "SmoothLLM GPU Wattage-Cap Benchmark Sweep",
) -> str:
    """Render a Markdown comparison table for a power-cap sweep report."""
    mode = report.get("mode", "llama_bench")
    lines: list[str] = [
        f"# {title}",
        "",
        f"- **Mode:** `{mode}`",
        f"- **Timestamp (UTC):** `{report.get('finished_utc') or report.get('started_utc')}`",
        "",
    ]

    if mode == "managed":
        lines.append(
            "| Profile | Active Caps | Aggregate tok/s | Δ tok/s | TTFT p50 (ms) | Avg Power (W) | Δ Power | Efficiency (tok/J) | Δ tok/J | Max Temp (°C) | Verdict |"
        )
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    else:
        lines.append(
            "| Profile | Active Caps | Decode (tok/s) | Δ tok/s | Prefill (tok/s) | Avg Power (W) | Δ Power | Efficiency (tok/J) | Δ tok/J | Max Temp (°C) | Verdict |"
        )
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")

    for row in report.get("comparisons", []):
        caps_map = row.get("active_caps_w") or {}
        caps_str = ", ".join(f"{k}={v:g}W" for k, v in sorted(caps_map.items())) or "—"
        if mode == "managed":
            ts_str = _fmt(row.get("aggregate_decode_tok_s") or row.get("decode_tok_s"), 2)
            mid_col = _fmt(row.get("ttft_p50_ms"), 1)
        else:
            ts_str = _fmt(row.get("decode_tok_s"), 2)
            mid_col = _fmt(row.get("prefill_tok_s"), 2)
        lines.append(
            f"| `{row['label']}` | `{caps_str}` | {ts_str} | {_fmt_delta(row.get('throughput_delta_pct'))} | "
            f"{mid_col} | {_fmt(row.get('avg_power_w'), 1)} | {_fmt_delta(row.get('power_delta_pct'))} | "
            f"{_fmt(row.get('tok_per_joule'), 4)} | {_fmt_delta(row.get('efficiency_delta_pct'))} | "
            f"{_fmt(row.get('max_temp_c'), 1)} | {row.get('verdict', '—')} |"
        )

    lines.append("")
    return "\n".join(lines)
