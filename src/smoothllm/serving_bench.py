"""Serving latency benchmark client (TTFT, p50/p95/p99 inter-token latency, throughput).

Targets unmodified upstream OpenAI-compatible streaming endpoints (llama-server, vLLM)
following docs/BENCHMARKS.md and docs/SERVING-LATENCY-RESEARCH.md.
"""

from __future__ import annotations

import concurrent.futures
import datetime as _dt
import hashlib
import json
import math
import random
import statistics
import time
import urllib.error
import urllib.request
from typing import Any

from smoothllm import __version__
from smoothllm.system import collect_system_report


def percentile(values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile (0..100) for a non-empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    frac = rank - lo
    return ordered[lo] + frac * (ordered[hi] - ordered[lo])


def _parse_sse_event(line: str) -> dict[str, Any] | None:
    """Parse one SSE `data:` line into content, reasoning, finish_reason, usage, and done."""
    if not line.startswith("data:"):
        return None
    payload = line[len("data:") :].strip()
    if not payload:
        return None
    if payload == "[DONE]":
        return {"done": True}
    try:
        obj = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None

    content_text: str | None = None
    reasoning_text: str | None = None
    finish_reason: str | None = None

    choices = obj.get("choices") or []
    if choices:
        choice0 = choices[0] or {}
        if choice0.get("finish_reason") is not None:
            finish_reason = str(choice0["finish_reason"])
        delta = choice0.get("delta") or {}
        content = delta.get("content")
        if isinstance(content, str) and content:
            content_text = content
        else:
            text = choice0.get("text")
            if isinstance(text, str) and text:
                content_text = text
        for key in ("reasoning_content", "reasoning"):
            rchunk = delta.get(key)
            if isinstance(rchunk, str) and rchunk:
                reasoning_text = rchunk
                break

    usage = obj.get("usage")
    completion_tokens: int | None = None
    prompt_tokens: int | None = None
    if isinstance(usage, dict):
        if usage.get("completion_tokens") is not None:
            try:
                completion_tokens = int(usage["completion_tokens"])
            except (TypeError, ValueError):
                pass
        if usage.get("prompt_tokens") is not None:
            try:
                prompt_tokens = int(usage["prompt_tokens"])
            except (TypeError, ValueError):
                pass

    return {
        "done": False,
        "content_text": content_text,
        "reasoning_text": reasoning_text,
        "finish_reason": finish_reason,
        "completion_tokens": completion_tokens,
        "prompt_tokens": prompt_tokens,
    }


def _extract_sse_delta_text(line: str) -> str | None:
    event = _parse_sse_event(line)
    if not event or event.get("done"):
        return None
    return event.get("content_text") or event.get("reasoning_text")


def run_single_streaming_request(
    url: str,
    model: str,
    prompt: str,
    max_tokens: int = 64,
    seed: int = 42,
    temperature: float = 0.0,
    timeout: float = 120.0,
    include_usage: bool = True,
    cancel_after_chunks: int | None = None,
    scheduled_arrival_t: float | None = None,
) -> dict[str, Any]:
    """Send one streaming chat-completion request and measure TTFT, inter-chunk latency, and usage.

    When `scheduled_arrival_t` (a `time.perf_counter()` timestamp) is provided, `ttft_ms`,
    `first_content_ms`, `first_reasoning_ms`, and `total_ms` are measured from the scheduled
    arrival time while `dispatch_lag_ms` captures sender/worker queue delay.
    """
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "seed": seed,
        "stream": True,
    }
    if include_usage:
        payload["stream_options"] = {"include_usage": True}

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )

    t_dispatch = time.perf_counter()
    t_origin = scheduled_arrival_t if scheduled_arrival_t is not None else t_dispatch
    dispatch_lag_ms = (
        round(max(0.0, (t_dispatch - scheduled_arrival_t) * 1000.0), 3)
        if scheduled_arrival_t is not None
        else 0.0
    )
    chunk_times: list[float] = []
    first_content_t: float | None = None
    first_reasoning_t: float | None = None
    saw_done = False
    finish_reason: str | None = None
    completion_tokens: int | None = None
    prompt_tokens: int | None = None
    cancelled = False

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                event = _parse_sse_event(line)
                if event is None:
                    continue
                if event.get("done"):
                    saw_done = True
                    break
                if event.get("finish_reason") is not None:
                    finish_reason = event["finish_reason"]
                if event.get("completion_tokens") is not None:
                    completion_tokens = event["completion_tokens"]
                if event.get("prompt_tokens") is not None:
                    prompt_tokens = event["prompt_tokens"]

                has_content = event.get("content_text") is not None
                has_reasoning = event.get("reasoning_text") is not None
                if has_content or has_reasoning:
                    now = time.perf_counter()
                    chunk_times.append(now)
                    if has_content and first_content_t is None:
                        first_content_t = now
                    if has_reasoning and first_reasoning_t is None:
                        first_reasoning_t = now
                    if cancel_after_chunks is not None and len(chunk_times) >= cancel_after_chunks:
                        cancelled = True
                        break
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "ok": False,
            "status": "error",
            "error": str(exc),
            "dispatch_lag_ms": dispatch_lag_ms,
        }

    t_end = time.perf_counter()
    total_ms = round((t_end - t_origin) * 1000.0, 3)

    if cancelled:
        return {
            "ok": False,
            "status": "cancelled",
            "error": f"cancelled after {len(chunk_times)} chunks",
            "chunk_count": len(chunk_times),
            "total_ms": total_ms,
            "dispatch_lag_ms": dispatch_lag_ms,
        }

    if not chunk_times:
        return {
            "ok": False,
            "status": "error",
            "error": "no streaming content chunks received",
            "total_ms": total_ms,
            "dispatch_lag_ms": dispatch_lag_ms,
        }

    if not saw_done and finish_reason is None:
        return {
            "ok": False,
            "status": "interrupted",
            "error": "stream ended before completion signal",
            "chunk_count": len(chunk_times),
            "total_ms": total_ms,
            "dispatch_lag_ms": dispatch_lag_ms,
        }

    ttft_ms = (chunk_times[0] - t_origin) * 1000.0
    inter_chunk_ms = [
        round((chunk_times[i] - chunk_times[i - 1]) * 1000.0, 3)
        for i in range(1, len(chunk_times))
    ]
    return {
        "ok": True,
        "status": "completed",
        "finish_reason": finish_reason,
        "ttft_ms": round(ttft_ms, 3),
        "first_content_ms": (
            round((first_content_t - t_origin) * 1000.0, 3)
            if first_content_t is not None
            else None
        ),
        "first_reasoning_ms": (
            round((first_reasoning_t - t_origin) * 1000.0, 3)
            if first_reasoning_t is not None
            else None
        ),
        "total_ms": total_ms,
        "dispatch_lag_ms": dispatch_lag_ms,
        "chunk_count": len(chunk_times),
        "completion_tokens": completion_tokens,
        "prompt_tokens": prompt_tokens,
        "inter_chunk_ms": inter_chunk_ms,
        "itl_ms": inter_chunk_ms,
    }


def summarize_serving_results(
    records: list[dict[str, Any]],
    elapsed_s: float,
    ttft_deadline_ms: float | None = None,
    total_deadline_ms: float | None = None,
) -> dict[str, Any]:
    ok_recs = [r for r in records if r.get("ok")]
    non_ok = [r for r in records if not r.get("ok")]
    interrupted = [r for r in non_ok if r.get("status") == "interrupted"]
    cancelled = [r for r in non_ok if r.get("status") == "cancelled"]
    errored = [r for r in non_ok if r.get("status") not in ("interrupted", "cancelled")]
    errors = [r.get("error", "unknown") for r in non_ok]

    ttfts = [float(r["ttft_ms"]) for r in ok_recs]
    first_contents = [
        float(r["first_content_ms"])
        for r in ok_recs
        if r.get("first_content_ms") is not None
    ]
    first_reasonings = [
        float(r["first_reasoning_ms"])
        for r in ok_recs
        if r.get("first_reasoning_ms") is not None
    ]
    totals = [float(r["total_ms"]) for r in ok_recs]
    dispatch_lags = [
        float(r["dispatch_lag_ms"])
        for r in records
        if r.get("dispatch_lag_ms") is not None
    ]

    pooled_gaps: list[float] = []
    max_gap_per_req: list[float] = []
    short_replies_without_gap = 0
    for r in ok_recs:
        gaps = r.get("inter_chunk_ms")
        if gaps is None:
            gaps = r.get("itl_ms", [])
        if gaps:
            float_gaps = [float(x) for x in gaps]
            pooled_gaps.extend(float_gaps)
            max_gap_per_req.append(max(float_gaps))
        else:
            short_replies_without_gap += 1

    total_chunks = sum(int(r.get("chunk_count", 0)) for r in ok_recs)

    usage_recs = [r for r in ok_recs if r.get("completion_tokens") is not None]
    usage_coverage = round(len(usage_recs) / len(ok_recs), 4) if ok_recs else 0.0
    if ok_recs and len(usage_recs) == len(ok_recs):
        completion_tokens_total: int | None = sum(
            int(r["completion_tokens"]) for r in usage_recs
        )
        completion_tokens_per_sec: float | None = (
            round(completion_tokens_total / elapsed_s, 3) if elapsed_s > 0 else 0.0
        )
    else:
        completion_tokens_total = None
        completion_tokens_per_sec = None

    has_deadlines = ttft_deadline_ms is not None or total_deadline_ms is not None
    if has_deadlines:
        on_time_count = 0
        for r in ok_recs:
            ttft_ok = ttft_deadline_ms is None or float(r["ttft_ms"]) <= ttft_deadline_ms
            total_ok = total_deadline_ms is None or float(r["total_ms"]) <= total_deadline_ms
            if ttft_ok and total_ok:
                on_time_count += 1
        on_time_fraction: float | None = (
            round(on_time_count / len(records), 4) if records else 0.0
        )
        on_time_rps: float | None = (
            round(on_time_count / elapsed_s, 3) if elapsed_s > 0 else 0.0
        )
    else:
        on_time_count = None
        on_time_fraction = None
        on_time_rps = None

    def _dist(vals: list[float]) -> dict[str, float] | None:
        if not vals:
            return None
        return {
            "mean": round(statistics.mean(vals), 3),
            "p50": round(percentile(vals, 50), 3),
            "p95": round(percentile(vals, 95), 3),
            "p99": round(percentile(vals, 99), 3),
        }

    pooled_dist = _dist(pooled_gaps)
    return {
        "requests_total": len(records),
        "requests_ok": len(ok_recs),
        "requests_failed": len(non_ok),
        "requests_error": len(errored),
        "requests_interrupted": len(interrupted),
        "requests_cancelled": len(cancelled),
        "errors": errors[:10],
        "elapsed_s": round(elapsed_s, 3),
        "requests_per_sec": round(len(ok_recs) / elapsed_s, 3) if elapsed_s > 0 else 0.0,
        "chunks_per_sec": round(total_chunks / elapsed_s, 3) if elapsed_s > 0 else 0.0,
        "usage_coverage": usage_coverage,
        "completion_tokens_total": completion_tokens_total,
        "completion_tokens_per_sec": completion_tokens_per_sec,
        "ttft_deadline_ms": ttft_deadline_ms,
        "total_deadline_ms": total_deadline_ms,
        "on_time_requests": on_time_count,
        "on_time_fraction": on_time_fraction,
        "on_time_requests_per_sec": on_time_rps,
        "dispatch_lag_ms": _dist(dispatch_lags) if dispatch_lags else None,
        "ttft_ms": _dist(ttfts),
        "first_content_ms": _dist(first_contents),
        "first_reasoning_ms": _dist(first_reasonings),
        "inter_chunk_latency_ms": pooled_dist,
        "inter_token_latency_ms": pooled_dist,
        "max_gap_per_request_ms": _dist(max_gap_per_req),
        "short_replies_without_gap": short_replies_without_gap,
        "request_latency_ms": _dist(totals),
    }


def _build_arrival_offsets(
    requests: int,
    arrival_rate_rps: float,
    arrival_mode: str,
    seed: int,
) -> list[float]:
    if arrival_rate_rps <= 0:
        raise ValueError("arrival_rate_rps must be > 0")
    if requests <= 0:
        return []
    if arrival_mode == "constant":
        step = 1.0 / arrival_rate_rps
        return [i * step for i in range(requests)]
    if arrival_mode == "poisson":
        rng = random.Random(seed)
        offsets = [0.0]
        for _ in range(1, requests):
            offsets.append(offsets[-1] + rng.expovariate(arrival_rate_rps))
        return offsets
    raise ValueError(f"Unsupported arrival_mode: {arrival_mode!r} (expected 'poisson' or 'constant')")


def run_serving_benchmark(
    url: str,
    model: str,
    prompt: str = "Explain NUMA locality in two sentences.",
    max_tokens: int = 64,
    requests: int = 10,
    concurrency: int = 1,
    warmup: int = 1,
    seed: int = 42,
    timeout: float = 120.0,
    include_usage: bool = True,
    prompts: list[str] | None = None,
    arrival_rate_rps: float | None = None,
    arrival_mode: str = "poisson",
    ttft_deadline_ms: float | None = None,
    total_deadline_ms: float | None = None,
    server_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run a controlled streaming serving benchmark against an OpenAI-compatible server."""
    prompt_list = [p for p in (prompts or []) if p] or [prompt]
    prompt_set_sha256 = hashlib.sha256(
        json.dumps(prompt_list, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    for _ in range(max(0, warmup)):
        run_single_streaming_request(
            url=url,
            model=model,
            prompt=prompt,
            max_tokens=max_tokens,
            seed=seed,
            timeout=timeout,
            include_usage=include_usage,
        )

    t0 = time.perf_counter()
    records: list[dict[str, Any]] = []
    workers = max(1, concurrency)
    if arrival_rate_rps is not None:
        offsets = _build_arrival_offsets(
            requests=requests,
            arrival_rate_rps=arrival_rate_rps,
            arrival_mode=arrival_mode,
            seed=seed,
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures: list[concurrent.futures.Future[dict[str, Any]]] = []
            for idx, offset_s in enumerate(offsets):
                scheduled_t = t0 + offset_s
                wait_s = scheduled_t - time.perf_counter()
                if wait_s > 0:
                    time.sleep(wait_s)
                req_prompt = prompt_list[idx % len(prompt_list)]
                futures.append(
                    pool.submit(
                        run_single_streaming_request,
                        url,
                        model,
                        req_prompt,
                        max_tokens,
                        seed + idx,
                        0.0,
                        timeout,
                        include_usage,
                        None,
                        scheduled_t,
                    )
                )
            for fut in concurrent.futures.as_completed(futures):
                records.append(fut.result())
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(
                    run_single_streaming_request,
                    url,
                    model,
                    prompt_list[idx % len(prompt_list)],
                    max_tokens,
                    seed + idx if len(prompt_list) > 1 else seed,
                    0.0,
                    timeout,
                    include_usage,
                )
                for idx in range(requests)
            ]
            for fut in concurrent.futures.as_completed(futures):
                records.append(fut.result())
    elapsed_s = time.perf_counter() - t0

    report: dict[str, Any] = {
        "schema_version": 2,
        "tool_version": __version__,
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "endpoint": url,
        "model": model,
        "parameters": {
            "max_tokens": max_tokens,
            "requests": requests,
            "concurrency": workers,
            "warmup": warmup,
            "seed": seed,
            "include_usage": include_usage,
            "unique_prompts": len(prompt_list),
            "prompt_set_sha256": prompt_set_sha256,
            "arrival_rate_rps": arrival_rate_rps,
            "arrival_mode": arrival_mode if arrival_rate_rps is not None else "closed_loop",
            "ttft_deadline_ms": ttft_deadline_ms,
            "total_deadline_ms": total_deadline_ms,
        },
        "system": collect_system_report(),
        "summary": summarize_serving_results(
            records,
            elapsed_s=elapsed_s,
            ttft_deadline_ms=ttft_deadline_ms,
            total_deadline_ms=total_deadline_ms,
        ),
        "raw_requests": records,
    }
    if server_manifest is not None:
        report["server_system"] = server_manifest.get("system", server_manifest)
    return report


def _extract_host_kernel(run: dict[str, Any]) -> tuple[str | None, str]:
    server_sys = run.get("server_system")
    if isinstance(server_sys, dict):
        rel = server_sys.get("kernel", {}).get("release")
        if rel:
            return str(rel), "server_manifest"
    return run.get("system", {}).get("kernel", {}).get("release"), "client"


def compare_serving_runs(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    """Compare two `smoothllm-bench serve` runs (lower latency = better, higher RPS = better)."""
    warnings: list[str] = []
    if baseline.get("model") != candidate.get("model"):
        warnings.append(
            f"model mismatch: baseline={baseline.get('model')}, candidate={candidate.get('model')}"
        )
    b_params = baseline.get("parameters", {})
    c_params = candidate.get("parameters", {})
    for key in ("max_tokens", "concurrency", "requests", "arrival_rate_rps"):
        if b_params.get(key) != c_params.get(key):
            warnings.append(
                f"parameter '{key}' mismatch: baseline={b_params.get(key)}, candidate={c_params.get(key)}"
            )

    b_sum = baseline.get("summary", {})
    c_sum = candidate.get("summary", {})

    b_failed = int(b_sum.get("requests_failed") or 0)
    c_failed = int(c_sum.get("requests_failed") or 0)
    if b_failed > 0:
        warnings.append(f"baseline run had {b_failed} failed/interrupted request(s)")
    if c_failed > 0:
        warnings.append(f"candidate run had {c_failed} failed/interrupted request(s)")

    b_ok = b_sum.get("requests_ok")
    c_ok = c_sum.get("requests_ok")
    if b_ok is not None and c_ok is not None and b_ok != c_ok:
        warnings.append(
            f"successful request count mismatch: baseline={b_ok}, candidate={c_ok}"
        )

    def _pct_delta(b_val: float | None, c_val: float | None) -> dict[str, float | None]:
        if b_val is None or c_val is None or b_val == 0:
            return {"baseline": b_val, "candidate": c_val, "delta_pct": None}
        return {
            "baseline": round(b_val, 3),
            "candidate": round(c_val, 3),
            "delta_pct": round(((c_val - b_val) / b_val) * 100.0, 2),
        }

    def _dist_delta(metric: str, fallback: str | None = None) -> dict[str, Any]:
        bd = b_sum.get(metric) or (b_sum.get(fallback) if fallback else None) or {}
        cd = c_sum.get(metric) or (c_sum.get(fallback) if fallback else None) or {}
        return {
            stat: _pct_delta(bd.get(stat), cd.get(stat))
            for stat in ("mean", "p50", "p95", "p99")
        }

    b_kern, b_kern_src = _extract_host_kernel(baseline)
    c_kern, c_kern_src = _extract_host_kernel(candidate)
    inter_chunk_delta = _dist_delta("inter_chunk_latency_ms", fallback="inter_token_latency_ms")
    return {
        "schema_version": 2,
        "valid_controlled_comparison": len(warnings) == 0,
        "warnings": warnings,
        "baseline_kernel": b_kern,
        "candidate_kernel": c_kern,
        "kernel_source": {"baseline": b_kern_src, "candidate": c_kern_src},
        "ttft_ms": _dist_delta("ttft_ms"),
        "first_content_ms": _dist_delta("first_content_ms"),
        "inter_chunk_latency_ms": inter_chunk_delta,
        "inter_token_latency_ms": inter_chunk_delta,
        "max_gap_per_request_ms": _dist_delta("max_gap_per_request_ms"),
        "requests_per_sec": _pct_delta(
            b_sum.get("requests_per_sec"), c_sum.get("requests_per_sec")
        ),
        "completion_tokens_per_sec": _pct_delta(
            b_sum.get("completion_tokens_per_sec"), c_sum.get("completion_tokens_per_sec")
        ),
        "on_time_requests_per_sec": _pct_delta(
            b_sum.get("on_time_requests_per_sec"), c_sum.get("on_time_requests_per_sec")
        ),
    }


def compare_serving_repeats(
    baseline_runs: list[dict[str, Any]],
    candidate_runs: list[dict[str, Any]],
    sigma_threshold: float = 2.0,
) -> dict[str, Any]:
    """Compare repeated serving runs using the 2*sqrt(sd_A^2 + sd_B^2) variance rule."""
    warnings: list[str] = []
    if len(baseline_runs) < 2 or len(candidate_runs) < 2:
        warnings.append(
            f"insufficient repeats for variance rule: baseline={len(baseline_runs)}, candidate={len(candidate_runs)}"
        )

    for label, runs in (("baseline", baseline_runs), ("candidate", candidate_runs)):
        for idx, run in enumerate(runs):
            failed = int(run.get("summary", {}).get("requests_failed") or 0)
            if failed > 0:
                warnings.append(f"{label}[{idx}] had {failed} failed/interrupted request(s)")

    def _extract(runs: list[dict[str, Any]], path: tuple[str, ...]) -> list[float]:
        vals: list[float] = []
        for run in runs:
            cur: Any = run.get("summary", {})
            for part in path:
                if not isinstance(cur, dict):
                    cur = None
                    break
                cur = cur.get(part)
            if cur is not None:
                vals.append(float(cur))
        return vals

    def _eval_metric(path: tuple[str, ...], higher_is_better: bool) -> dict[str, Any] | None:
        b_vals = _extract(baseline_runs, path)
        c_vals = _extract(candidate_runs, path)
        if not b_vals or not c_vals:
            return None
        b_mean = statistics.mean(b_vals)
        c_mean = statistics.mean(c_vals)
        b_sd = statistics.stdev(b_vals) if len(b_vals) > 1 else 0.0
        c_sd = statistics.stdev(c_vals) if len(c_vals) > 1 else 0.0
        combined_sd = math.hypot(b_sd, c_sd)
        gain = (c_mean - b_mean) if higher_is_better else (b_mean - c_mean)
        delta_pct = ((c_mean - b_mean) / b_mean * 100.0) if b_mean != 0 else None

        if len(b_vals) < 2 or len(c_vals) < 2:
            verdict = "insufficient_repeats"
        elif combined_sd == 0.0:
            verdict = "improved" if gain > 0 else ("regressed" if gain < 0 else "within_noise")
        elif gain > sigma_threshold * combined_sd:
            verdict = "improved"
        elif gain < -sigma_threshold * combined_sd:
            verdict = "regressed"
        else:
            verdict = "within_noise"

        return {
            "baseline_mean": round(b_mean, 3),
            "baseline_sd": round(b_sd, 3),
            "candidate_mean": round(c_mean, 3),
            "candidate_sd": round(c_sd, 3),
            "combined_sd": round(combined_sd, 3),
            "delta_pct": round(delta_pct, 2) if delta_pct is not None else None,
            "verdict": verdict,
        }

    metrics = {
        "requests_per_sec": _eval_metric(("requests_per_sec",), higher_is_better=True),
        "completion_tokens_per_sec": _eval_metric(("completion_tokens_per_sec",), higher_is_better=True),
        "on_time_requests_per_sec": _eval_metric(("on_time_requests_per_sec",), higher_is_better=True),
        "ttft_p99_ms": _eval_metric(("ttft_ms", "p99"), higher_is_better=False),
        "max_gap_per_request_p99_ms": _eval_metric(("max_gap_per_request_ms", "p99"), higher_is_better=False),
    }
    return {
        "schema_version": 2,
        "sigma_threshold": sigma_threshold,
        "baseline_repeats": len(baseline_runs),
        "candidate_repeats": len(candidate_runs),
        "valid_controlled_comparison": len(warnings) == 0,
        "warnings": warnings,
        "metrics": {k: v for k, v in metrics.items() if v is not None},
    }
