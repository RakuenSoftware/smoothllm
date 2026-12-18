"""Managed multi-engine benchmark execution engine (M6 / INFERENCE-PLATFORM §8).

Executes profiles from bench/suites/0.5-managed-engines.json against live managed
deployments (llama.cpp, Radiance, Strata, and aimee-native bridges), measuring real
TTFT percentiles, inter-token latency, per-stream and aggregate decode throughput,
repeat variance, and optional sysfs GPU energy telemetry. Never fabricates results
when no live deployment/endpoint is reachable.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import statistics
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from smoothllm.gateway import resolve_deployment_route
from smoothllm.gpu_power import (
    DEFAULT_GPU_CAP_STATE_PATH,
    GpuPowerSampler,
    apply_gpu_power_caps,
    probe_gpu_power_caps,
    restore_gpu_power_caps,
)
from smoothllm.state import StateStore, utc_now_iso

DEFAULT_SUITE_CANDIDATES = (
    Path(__file__).resolve().parent.parent.parent / "bench/suites/0.5-managed-engines.json",
    Path("/usr/share/smoothllm/suites/0.5-managed-engines.json"),
)


def load_managed_suite_profile(
    profile_id: str,
    *,
    suite_path: Path | None = None,
) -> tuple[dict[str, Any], int]:
    """Load a profile and default repeat count from 0.5-managed-engines.json."""
    candidates = (suite_path,) if suite_path else DEFAULT_SUITE_CANDIDATES
    for sc in candidates:
        if sc and sc.is_file():
            try:
                data = json.loads(sc.read_text(encoding="utf-8"))
                repeats = max(1, int(data.get("repeats") or 3))
                match = next((p for p in data.get("profiles", []) if p.get("id") == profile_id), None)
                if match:
                    return dict(match), repeats
            except (OSError, ValueError):
                pass
            break
    return {
        "id": profile_id,
        "prompt_tokens": 512,
        "gen_tokens": 128,
        "concurrency": 1,
        "kv_cache_dtype": "q8_0",
        "aimee_native": False,
        "collect_energy_watts": True,
    }, 3


def _sample_gpu_power_watts(system_root: Path = Path("/")) -> float | None:
    """Read aggregate AMD/DRM hwmon power1_average in watts if available; None otherwise."""
    drm_root = system_root / "sys/class/drm"
    if not drm_root.is_dir():
        return None
    watts: list[float] = []
    for pwr_file in sorted(drm_root.glob("card*/device/hwmon/hwmon*/power1_average")):
        try:
            raw = pwr_file.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                watts.append(int(raw) / 1_000_000.0)
        except OSError:
            continue
    return round(sum(watts), 3) if watts else None


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(ordered[lo], 3)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo), 3)


def _single_completion_request(
    *,
    endpoint_url: str,
    model_alias: str,
    prompt_text: str,
    max_tokens: int,
    aimee_native: bool,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Execute one OpenAI chat completion request (streaming SSE or JSON) and time TTFT/ITL/decode."""
    url = endpoint_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"

    payload = json.dumps(
        {
            "model": model_alias,
            "stream": True,
            "temperature": 0.0,
            "seed": 42,
            "max_tokens": max_tokens,
            "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": prompt_text}],
        }
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
    }
    if aimee_native:
        headers["X-Aimee-Persona"] = "benchmark"
        headers["X-Aimee-Role"] = "evaluator"

    t0 = time.perf_counter()
    first_tok_t: float | None = None
    prev_tok_t: float | None = None
    itls_ms: list[float] = []
    chunk_tokens = 0
    usage_completion: int | None = None
    usage_prompt: int | None = None

    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in ctype:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[len("data:") :].strip()
                if data_str == "[DONE]":
                    break
                try:
                    ev = json.loads(data_str)
                except ValueError:
                    continue
                usage = ev.get("usage") if isinstance(ev, dict) else None
                if isinstance(usage, dict):
                    if isinstance(usage.get("completion_tokens"), int):
                        usage_completion = usage["completion_tokens"]
                    if isinstance(usage.get("prompt_tokens"), int):
                        usage_prompt = usage["prompt_tokens"]
                choices = ev.get("choices") if isinstance(ev, dict) else None
                delta = choices[0].get("delta", {}) if isinstance(choices, list) and choices else {}
                if isinstance(delta, dict) and (delta.get("content") or delta.get("reasoning_content")):
                    now = time.perf_counter()
                    if first_tok_t is None:
                        first_tok_t = now
                    elif prev_tok_t is not None:
                        itls_ms.append((now - prev_tok_t) * 1000.0)
                    prev_tok_t = now
                    chunk_tokens += 1
        else:
            raw_json = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw_json)
            now = time.perf_counter()
            first_tok_t = now
            usage = body.get("usage") if isinstance(body, dict) else None
            if isinstance(usage, dict):
                if isinstance(usage.get("completion_tokens"), int):
                    usage_completion = usage["completion_tokens"]
                if isinstance(usage.get("prompt_tokens"), int):
                    usage_prompt = usage["prompt_tokens"]
            if usage_completion is None:
                choices = body.get("choices") if isinstance(body, dict) else None
                text = (
                    str((choices[0].get("message") or {}).get("content") or "")
                    if isinstance(choices, list) and choices
                    else ""
                )
                chunk_tokens = max(1, len(text.split()))

    t1 = time.perf_counter()
    completion_tokens = usage_completion if usage_completion is not None else max(1, chunk_tokens)
    total_s = max(1e-6, t1 - t0)
    ttft_ms = ((first_tok_t or t1) - t0) * 1000.0
    decode_s = max(1e-6, t1 - (first_tok_t or t0)) if completion_tokens > 1 and first_tok_t and t1 > first_tok_t else total_s
    decode_tok_s = completion_tokens / decode_s
    return {
        "ttft_ms": round(ttft_ms, 3),
        "total_ms": round(total_s * 1000.0, 3),
        "prompt_tokens": usage_prompt,
        "completion_tokens": completion_tokens,
        "decode_tok_s": round(decode_tok_s, 3),
        "itls_ms": itls_ms,
    }


def run_managed_benchmark(
    *,
    engine: str,
    model_id: str,
    model_alias: str,
    endpoint_url: str,
    profile_id: str = "short_ctx_single",
    suite_path: Path | None = None,
    repeats_override: int | None = None,
    concurrency_override: int | None = None,
    max_tokens_override: int | None = None,
    hardware_arch: str = "",
    device_pool: list[str] | None = None,
    system_root: Path = Path("/"),
    is_cancelled: Callable[[], bool] | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    gpu_power_caps: dict[str, float] | None = None,
    sample_interval_s: float = 0.5,
    apply_cap_fn: Callable[[dict[str, float]], dict[str, Any]] | None = None,
    restore_cap_fn: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute a real measured managed benchmark profile against an OpenAI-compatible endpoint."""
    profile, default_repeats = load_managed_suite_profile(profile_id, suite_path=suite_path)
    repeats = max(1, int(repeats_override if repeats_override is not None else default_repeats))
    concurrency = max(1, int(concurrency_override if concurrency_override is not None else profile.get("concurrency", 1)))
    max_tokens = max(1, int(max_tokens_override if max_tokens_override is not None else profile.get("gen_tokens", 128)))
    prompt_tokens = max(16, int(profile.get("prompt_tokens", 512)))
    aimee_native = bool(profile.get("aimee_native", False))
    collect_energy = bool(profile.get("collect_energy_watts", True))

    # Build deterministic synthetic prompt scaled to approximate prompt_tokens
    prompt_words = min(prompt_tokens, 2048)
    prompt_text = " ".join(["benchmark"] * prompt_words)

    cap_state_path = (
        DEFAULT_GPU_CAP_STATE_PATH
        if system_root == Path("/")
        else system_root / "run/smoothllm/gpu-power-cap-state.json"
    )
    if gpu_power_caps:
        cap_res = (
            apply_cap_fn(gpu_power_caps)
            if apply_cap_fn is not None
            else apply_gpu_power_caps(gpu_power_caps, root=system_root, state_path=cap_state_path)
        )
        if not cap_res.get("ok"):
            raise RuntimeError(
                f"Failed to apply GPU power caps: {cap_res.get('errors') or cap_res}"
            )

    round_results: list[dict[str, Any]] = []
    all_ttfts: list[float] = []
    all_itls: list[float] = []
    per_stream_rates: list[float] = []
    agg_rates: list[float] = []
    power_samples: list[float] = []
    power_telemetry: dict[str, Any] | None = None
    active_caps_w: dict[str, float] = {}

    try:
        active_devices = probe_gpu_power_caps(root=system_root)
        active_caps_w = {
            str(d["device_id"]): float(d["current_cap_w"])
            for d in active_devices
            if d.get("current_cap_w") is not None
        }

        sampler = GpuPowerSampler(interval_s=sample_interval_s, root=system_root) if collect_energy else None
        if sampler is not None:
            sampler.start()
        try:
            for r_idx in range(repeats):
                if is_cancelled and is_cancelled():
                    return {"cancelled": True, "completed_rounds": r_idx}
                if progress_cb:
                    progress_cb(r_idx, repeats, f"Running repeat {r_idx + 1}/{repeats} ({profile_id}, c={concurrency})")

                if collect_energy:
                    p0 = _sample_gpu_power_watts(system_root)
                    if p0 is not None:
                        power_samples.append(p0)

                round_t0 = time.perf_counter()
                samples: list[dict[str, Any]] = []
                with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
                    futs = [
                        pool.submit(
                            _single_completion_request,
                            endpoint_url=endpoint_url,
                            model_alias=model_alias,
                            prompt_text=prompt_text,
                            max_tokens=max_tokens,
                            aimee_native=aimee_native,
                        )
                        for _ in range(concurrency)
                    ]
                    for fut in concurrent.futures.as_completed(futs):
                        samples.append(fut.result())
                round_wall_s = max(1e-6, time.perf_counter() - round_t0)

                if collect_energy:
                    p1 = _sample_gpu_power_watts(system_root)
                    if p1 is not None:
                        power_samples.append(p1)

                total_completion = sum(int(s["completion_tokens"]) for s in samples)
                agg_tok_s = total_completion / round_wall_s
                agg_rates.append(agg_tok_s)
                for s in samples:
                    all_ttfts.append(float(s["ttft_ms"]))
                    all_itls.extend(float(x) for x in s["itls_ms"])
                    per_stream_rates.append(float(s["decode_tok_s"]))

                round_results.append(
                    {
                        "repeat": r_idx + 1,
                        "wall_s": round(round_wall_s, 4),
                        "total_completion_tokens": total_completion,
                        "aggregate_decode_tok_s": round(agg_tok_s, 3),
                        "samples": [
                            {k: v for k, v in s.items() if k != "itls_ms"}
                            for s in samples
                        ],
                    }
                )
        finally:
            if sampler is not None:
                power_telemetry = sampler.stop()
    finally:
        if gpu_power_caps:
            if restore_cap_fn is not None:
                restore_cap_fn()
            else:
                restore_gpu_power_caps(root=system_root, state_path=cap_state_path)

    if progress_cb:
        progress_cb(repeats, repeats, f"Completed {repeats} repeat(s) for {profile_id}")

    avg_decode = round(statistics.mean(per_stream_rates), 3) if per_stream_rates else 0.0
    avg_agg = round(statistics.mean(agg_rates), 3) if agg_rates else 0.0
    decode_sd = round(statistics.stdev(agg_rates), 3) if len(agg_rates) > 1 else 0.0
    sampler_total = (power_telemetry or {}).get("total_power_w") or {}
    if sampler_total.get("mean") is not None:
        avg_watts = round(float(sampler_total["mean"]), 3)
    else:
        avg_watts = round(statistics.mean(power_samples), 3) if power_samples else None
    max_watts = round(float(sampler_total["max"]), 3) if sampler_total.get("max") is not None else None
    per_gpu_temps = (power_telemetry or {}).get("per_gpu_max_temp_c") or {}
    max_temp_c = (
        max((float(v["max"]) for v in per_gpu_temps.values() if v.get("max") is not None), default=None)
        if per_gpu_temps
        else None
    )
    tok_per_joule = round(avg_agg / avg_watts, 4) if (avg_watts and avg_watts > 0) else None

    metrics: dict[str, Any] = {
        "decode_tok_s": avg_decode,
        "aggregate_decode_tok_s": avg_agg,
        "decode_tok_s_sd": decode_sd,
        "ttft_p50_ms": _percentile(all_ttfts, 50.0),
        "ttft_p95_ms": _percentile(all_ttfts, 95.0),
        "ttft_p99_ms": _percentile(all_ttfts, 99.0),
        "itl_p50_ms": _percentile(all_itls, 50.0),
        "concurrency": concurrency,
        "repeats": repeats,
        "prompt_tokens_target": prompt_tokens,
        "gen_tokens_target": max_tokens,
        "avg_power_watts": avg_watts,
        "max_power_watts": max_watts,
        "max_temp_c": max_temp_c,
        "tok_per_joule": tok_per_joule,
        "gpu_power_caps_w": active_caps_w or None,
    }
    if profile_id.startswith("long_ctx"):
        metrics["long_ctx_tok_s"] = avg_decode

    return {
        "schema_version": 2,
        "cancelled": False,
        "measured": True,
        "timestamp_utc": utc_now_iso(),
        "engine": engine,
        "model_id": model_id,
        "model_alias": model_alias,
        "endpoint_url": endpoint_url,
        "profile": profile,
        "hardware_arch": hardware_arch,
        "device_pool": device_pool or [],
        "aimee_native_enabled": aimee_native,
        "gpu_power_caps": {
            "requested": dict(gpu_power_caps) if gpu_power_caps else None,
            "active_caps_w": active_caps_w,
        },
        "power_telemetry": power_telemetry,
        "metrics": metrics,
        "rounds": round_results,
    }


def execute_managed_benchmark_operation(
    *,
    store: StateStore,
    operation_id: str,
    engine: str,
    model_id: str,
    profile_id: str,
    benchmarks_dir: Path,
    log_fn: Callable[[str], None],
    deployment_id: str | None = None,
    endpoint_url: str | None = None,
    hardware_arch: str = "",
    repeats_override: int | None = None,
    concurrency_override: int | None = None,
    max_tokens_override: int | None = None,
    system_root: Path = Path("/"),
    gpu_power_caps: dict[str, float] | None = None,
    apply_cap_fn: Callable[[dict[str, float]], dict[str, Any]] | None = None,
    restore_cap_fn: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute a tracked SQLite benchmark operation and persist measured results + JSON export."""
    profile, _ = load_managed_suite_profile(profile_id)
    needs_aimee = bool(profile.get("aimee_native", False))

    target_dep: dict[str, Any] | None = None
    if deployment_id:
        target_dep = store.get_deployment(deployment_id)
    else:
        for dep in store.list_deployments():
            if dep["engine"] == engine and dep["model_id"] == model_id:
                rt = dep.get("runtime") or {}
                if rt.get("readiness") == "ready":
                    target_dep = dep
                    break

    resolved_url = endpoint_url
    model_alias = model_id
    device_pool: list[str] = []
    if target_dep is not None:
        route = resolve_deployment_route(target_dep)
        model_alias = route["alias"]
        device_pool = list(target_dep.get("device_pool") or [])
        if not resolved_url:
            if needs_aimee and not route["aimee_native_enabled"]:
                msg = (
                    f"Profile '{profile_id}' requires aimee_native enabled, "
                    f"but deployment '{route['alias']}' has aimee_native disabled."
                )
                log_fn(f"ERROR: {msg}")
                store.update_operation(
                    operation_id,
                    state="failed",
                    error_code="aimee_native_required",
                    error_summary=msg,
                )
                return {"ok": False, "error": msg}
            resolved_url = route["managed_endpoint"] if needs_aimee else route["direct_endpoint"]

    if not resolved_url:
        msg = (
            f"No running deployment found for engine={engine!r} model={model_id!r}; "
            "start a managed deployment or supply endpoint_url to record real measurements."
        )
        log_fn(f"ERROR: {msg}")
        store.update_operation(
            operation_id,
            state="failed",
            error_code="no_running_deployment",
            error_summary=msg,
        )
        return {"ok": False, "error": msg}

    store.update_operation(
        operation_id,
        state="running",
        progress_current=0,
        progress_total=repeats_override or 3,
        progress_message=f"Running {profile_id} benchmark against {resolved_url}",
    )
    log_fn(f"Starting measured benchmark {profile_id} on {engine} ({resolved_url}, alias={model_alias})")

    def _is_cancelled() -> bool:
        cur = store.get_operation(operation_id)
        return bool(cur and cur["state"] == "cancelling")

    def _on_progress(cur: int, tot: int, msg: str) -> None:
        store.update_operation(
            operation_id,
            progress_current=cur,
            progress_total=tot,
            progress_message=msg,
        )
        log_fn(f"[{cur}/{tot}] {msg}")

    try:
        report = run_managed_benchmark(
            engine=engine,
            model_id=model_id,
            model_alias=model_alias,
            endpoint_url=resolved_url,
            profile_id=profile_id,
            repeats_override=repeats_override,
            concurrency_override=concurrency_override,
            max_tokens_override=max_tokens_override,
            hardware_arch=hardware_arch,
            device_pool=device_pool,
            system_root=system_root,
            is_cancelled=_is_cancelled,
            progress_cb=_on_progress,
            gpu_power_caps=gpu_power_caps,
            apply_cap_fn=apply_cap_fn,
            restore_cap_fn=restore_cap_fn,
        )
    except (OSError, urllib.error.URLError, ValueError, RuntimeError) as exc:
        msg = f"Benchmark endpoint {resolved_url} failed: {exc}"
        log_fn(f"ERROR: {msg}")
        store.update_operation(
            operation_id,
            state="failed",
            error_code="endpoint_unreachable",
            error_summary=msg,
        )
        return {"ok": False, "error": msg}

    if report.get("cancelled"):
        log_fn("Benchmark cancelled by operator")
        store.update_operation(
            operation_id,
            state="cancelled",
            progress_message="Benchmark cancelled by operator",
        )
        return {"ok": False, "cancelled": True}

    out_filename = ""
    try:
        benchmarks_dir.mkdir(parents=True, exist_ok=True)
        out_path = benchmarks_dir / f"managed-{engine}-{profile_id}-{operation_id}.json"
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        out_filename = out_path.name
    except OSError:
        out_filename = ""

    rec = store.record_benchmark(
        engine=engine,
        model_id=model_id,
        metrics=report["metrics"],
        deployment_id=target_dep["id"] if target_dep else None,
        hardware_arch=hardware_arch,
        profile=profile_id,
        aimee_native_enabled=needs_aimee,
        measured=True,
        source_file=out_filename,
    )
    log_fn(
        f"Benchmark succeeded ({rec['id']}): decode={report['metrics']['decode_tok_s']} tok/s, "
        f"agg={report['metrics']['aggregate_decode_tok_s']} tok/s, "
        f"ttft_p50={report['metrics']['ttft_p50_ms']} ms"
    )
    store.update_operation(
        operation_id,
        state="succeeded",
        progress_message=(
            f"Measured {report['metrics']['decode_tok_s']} tok/s "
            f"(agg {report['metrics']['aggregate_decode_tok_s']} tok/s, {rec['id']})"
        ),
    )
    return {"ok": True, "benchmark": rec, "report": report, "source_file": out_filename}
