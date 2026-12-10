"""Serving latency benchmark client (TTFT, p50/p95/p99 inter-token latency, throughput).

Targets unmodified upstream OpenAI-compatible streaming endpoints (llama-server, vLLM)
following docs/BENCHMARKS.md and docs/SERVING-LATENCY-RESEARCH.md.
"""

from __future__ import annotations

import concurrent.futures
import datetime as _dt
import json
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


def _extract_sse_delta_text(line: str) -> str | None:
    if not line.startswith("data:"):
        return None
    payload = line[len("data:") :].strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        obj = json.loads(payload)
    except ValueError:
        return None
    choices = obj.get("choices") or []
    if not choices:
        return None
    delta = choices[0].get("delta") or {}
    for key in ("content", "reasoning_content", "reasoning"):
        chunk = delta.get(key)
        if isinstance(chunk, str) and chunk:
            return chunk
    text = choices[0].get("text")
    if isinstance(text, str) and text:
        return text
    return None


def run_single_streaming_request(
    url: str,
    model: str,
    prompt: str,
    max_tokens: int = 64,
    seed: int = 42,
    temperature: float = 0.0,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Send one streaming chat-completion request and measure TTFT and inter-chunk latency."""
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "seed": seed,
            "stream": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )

    t_start = time.perf_counter()
    chunk_times: list[float] = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if _extract_sse_delta_text(line) is not None:
                    chunk_times.append(time.perf_counter())
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"ok": False, "error": str(exc)}

    t_end = time.perf_counter()
    if not chunk_times:
        return {"ok": False, "error": "no streaming content chunks received"}

    ttft_ms = (chunk_times[0] - t_start) * 1000.0
    itl_ms = [
        (chunk_times[i] - chunk_times[i - 1]) * 1000.0
        for i in range(1, len(chunk_times))
    ]
    total_ms = (t_end - t_start) * 1000.0
    return {
        "ok": True,
        "ttft_ms": round(ttft_ms, 3),
        "total_ms": round(total_ms, 3),
        "chunk_count": len(chunk_times),
        "itl_ms": [round(x, 3) for x in itl_ms],
    }


def summarize_serving_results(
    records: list[dict[str, Any]],
    elapsed_s: float,
) -> dict[str, Any]:
    ok_recs = [r for r in records if r.get("ok")]
    errors = [r.get("error", "unknown") for r in records if not r.get("ok")]
    ttfts = [float(r["ttft_ms"]) for r in ok_recs]
    totals = [float(r["total_ms"]) for r in ok_recs]
    itls = [float(x) for r in ok_recs for x in r.get("itl_ms", [])]
    total_chunks = sum(int(r.get("chunk_count", 0)) for r in ok_recs)

    def _dist(vals: list[float]) -> dict[str, float] | None:
        if not vals:
            return None
        return {
            "mean": round(statistics.mean(vals), 3),
            "p50": round(percentile(vals, 50), 3),
            "p95": round(percentile(vals, 95), 3),
            "p99": round(percentile(vals, 99), 3),
        }

    return {
        "requests_total": len(records),
        "requests_ok": len(ok_recs),
        "requests_failed": len(errors),
        "errors": errors[:10],
        "elapsed_s": round(elapsed_s, 3),
        "requests_per_sec": round(len(ok_recs) / elapsed_s, 3) if elapsed_s > 0 else 0.0,
        "chunks_per_sec": round(total_chunks / elapsed_s, 3) if elapsed_s > 0 else 0.0,
        "ttft_ms": _dist(ttfts),
        "inter_token_latency_ms": _dist(itls),
        "request_latency_ms": _dist(totals),
    }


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
) -> dict[str, Any]:
    """Run a controlled streaming serving benchmark against an OpenAI-compatible server."""
    for _ in range(max(0, warmup)):
        run_single_streaming_request(
            url=url,
            model=model,
            prompt=prompt,
            max_tokens=max_tokens,
            seed=seed,
            timeout=timeout,
        )

    t0 = time.perf_counter()
    records: list[dict[str, Any]] = []
    workers = max(1, concurrency)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(
                run_single_streaming_request,
                url,
                model,
                prompt,
                max_tokens,
                seed,
                0.0,
                timeout,
            )
            for _ in range(requests)
        ]
        for fut in concurrent.futures.as_completed(futures):
            records.append(fut.result())
    elapsed_s = time.perf_counter() - t0

    return {
        "schema_version": 1,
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
        },
        "system": collect_system_report(),
        "summary": summarize_serving_results(records, elapsed_s=elapsed_s),
        "raw_requests": records,
    }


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
    for key in ("max_tokens", "concurrency", "requests"):
        if b_params.get(key) != c_params.get(key):
            warnings.append(
                f"parameter '{key}' mismatch: baseline={b_params.get(key)}, candidate={c_params.get(key)}"
            )

    b_sum = baseline.get("summary", {})
    c_sum = candidate.get("summary", {})

    def _pct_delta(b_val: float | None, c_val: float | None) -> dict[str, float | None]:
        if b_val is None or c_val is None or b_val == 0:
            return {"baseline": b_val, "candidate": c_val, "delta_pct": None}
        return {
            "baseline": round(b_val, 3),
            "candidate": round(c_val, 3),
            "delta_pct": round(((c_val - b_val) / b_val) * 100.0, 2),
        }

    def _dist_delta(metric: str) -> dict[str, Any]:
        bd = b_sum.get(metric) or {}
        cd = c_sum.get(metric) or {}
        return {
            stat: _pct_delta(bd.get(stat), cd.get(stat))
            for stat in ("mean", "p50", "p95", "p99")
        }

    return {
        "schema_version": 1,
        "valid_controlled_comparison": len(warnings) == 0,
        "warnings": warnings,
        "baseline_kernel": baseline.get("system", {}).get("kernel", {}).get("release"),
        "candidate_kernel": candidate.get("system", {}).get("kernel", {}).get("release"),
        "ttft_ms": _dist_delta("ttft_ms"),
        "inter_token_latency_ms": _dist_delta("inter_token_latency_ms"),
        "requests_per_sec": _pct_delta(
            b_sum.get("requests_per_sec"), c_sum.get("requests_per_sec")
        ),
    }
