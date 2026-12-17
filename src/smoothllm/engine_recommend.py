"""Benchmark-driven engine and placement recommender (M6 / INFERENCE-PLATFORM §8).

Recommends among installed, compatible, admitted P0 engines (llama.cpp, Radiance, Strata)
using observed capabilities and measured local benchmarks stored in SQLite.
Explicitly distinguishes measured evidence from targets / no_measured_data and supports
validated manual operator overrides.
"""

from __future__ import annotations

from typing import Any

from smoothllm.adapters.base import (
    QUALIFICATION_TIER_ORDER,
    DeploymentIntent,
    EngineRegistry,
    HostInventory,
    ModelRecord,
)
from smoothllm.scheduler import evaluate_admission
from smoothllm.state import StateStore


VALID_RECOMMEND_PREFERENCES = ("throughput", "latency", "efficiency", "long_context")


def _benchmark_score(metrics: dict[str, Any], preference: str) -> float:
    if preference == "latency":
        ttft = metrics.get("ttft_p50_ms", metrics.get("ttft_ms"))
        return -float(ttft) if ttft is not None else -1e9
    if preference == "efficiency":
        return float(metrics.get("tok_per_joule") or 0.0)
    if preference == "long_context":
        return float(
            metrics.get("long_ctx_tok_s")
            or metrics.get("decode_tok_s")
            or metrics.get("tg_tok_s")
            or 0.0
        )
    return float(metrics.get("decode_tok_s") or metrics.get("tg_tok_s") or 0.0)


def recommend_engine_for_model(
    *,
    store: StateStore,
    registry: EngineRegistry,
    model: ModelRecord,
    host: HostInventory,
    device_pool: list[str] | None = None,
    max_tokens_per_seq: int = 8192,
    max_num_seqs: int = 1,
    kv_cache_dtype: str = "q8_0",
    preference: str = "throughput",
    manual_override_engine: str | None = None,
) -> dict[str, Any]:
    """Rank P0 engines using capability contracts, admission checks, and measured benchmarks."""
    if preference not in VALID_RECOMMEND_PREFERENCES:
        raise ValueError(f"preference must be one of {', '.join(VALID_RECOMMEND_PREFERENCES)}")
    pool = device_pool if device_pool is not None else [d.device_id for d in host.devices]
    dev_map = host.devices_by_id()
    pool_arches = sorted({dev_map[d].arch for d in pool if d in dev_map and dev_map[d].arch})
    arch_sig = "+".join(pool_arches)

    # Fetch measured local benchmarks only (measured=True); never treat targets as measurements
    all_benchmarks = [
        b for b in store.list_benchmarks(model_id=model.id, limit=200) if b.get("measured")
    ]

    candidates: list[dict[str, Any]] = []
    for adapter in registry.all():
        install = adapter.probe_installation(host)
        compat = adapter.inspect_model(model, install, host)
        intent = DeploymentIntent(
            deployment_id=f"rec-{adapter.engine_id}",
            alias=f"rec-{adapter.engine_id}",
            engine_id=adapter.engine_id,
            model_id=model.id,
            device_pool=tuple(pool),
            max_tokens_per_seq=max_tokens_per_seq,
            max_num_seqs=max_num_seqs,
            kv_cache_dtype=kv_cache_dtype,
        )
        plan = adapter.estimate_resources(intent, model, host)
        spec = adapter.validate_and_render(intent, model, plan, install, host)
        admission = evaluate_admission(store, plan, host)

        matched_benches = [
            b
            for b in all_benchmarks
            if b["engine"] == adapter.engine_id
            and (not b.get("hardware_arch") or b["hardware_arch"] in (arch_sig, *pool_arches))
        ]
        best_bench = None
        best_score: float | None = None
        if matched_benches:
            best_bench = max(
                matched_benches,
                key=lambda b: _benchmark_score(b.get("metrics") or {}, preference),
            )
            best_score = _benchmark_score(best_bench.get("metrics") or {}, preference)

        eligible = install.installed and compat.compatible and spec.valid and admission.admitted
        tier_rank = QUALIFICATION_TIER_ORDER.get(compat.qualification_tier, 0)
        measured_tok_s = (
            float((best_bench.get("metrics") or {}).get("decode_tok_s") or (best_bench.get("metrics") or {}).get("tg_tok_s") or 0.0)
            if best_bench
            else None
        )
        evidence_status = "measured" if best_bench is not None else "no_measured_data"

        reasons: list[str] = []
        if not install.installed:
            reasons.append(f"{adapter.engine_id} is not installed")
        if not compat.compatible:
            reasons.extend(compat.reasons)
        if not spec.valid:
            reasons.extend(i.message for i in spec.issues)
        if not admission.admitted:
            reasons.append("per-device resource admission rejected")
        if best_bench:
            reasons.append(
                f"Measured local benchmark ({best_bench['id']}): "
                f"{measured_tok_s:.1f} tok/s decode"
                if measured_tok_s is not None
                else f"Measured local benchmark ({best_bench['id']}) available"
            )
        else:
            reasons.append("No measured local benchmark for this engine/model/hardware pair yet.")

        candidates.append(
            {
                "engine_id": adapter.engine_id,
                "installed": install.installed,
                "compatible": compat.compatible,
                "valid_spec": spec.valid,
                "admitted": admission.admitted,
                "eligible": eligible,
                "qualification_tier": compat.qualification_tier,
                "evidence_status": evidence_status,
                "measured_benchmark": best_bench,
                "measured_decode_tok_s": measured_tok_s,
                "preference_score": best_score,
                "aimee_native_supported": compat.aimee_native.supported,
                "aimee_native_default_enabled": compat.aimee_native.default_enabled,
                "required_packages": list(compat.required_packages),
                "reasons": reasons,
                "_sort_key": (
                    1 if eligible else 0,
                    1 if best_bench is not None else 0,
                    best_score if best_score is not None else -1e12,
                    tier_rank,
                    1 if install.installed else 0,
                ),
            }
        )

    candidates.sort(key=lambda c: c["_sort_key"], reverse=True)
    for c in candidates:
        c.pop("_sort_key", None)

    selected = next((c for c in candidates if c["eligible"]), None)
    override_applied = False
    override_error: str | None = None

    if manual_override_engine:
        match = next((c for c in candidates if c["engine_id"] == manual_override_engine), None)
        if match is None:
            override_error = f"unknown engine {manual_override_engine!r}"
        else:
            selected = match
            override_applied = True

    return {
        "model_id": model.id,
        "preference": preference,
        "device_pool": pool,
        "hardware_arch": arch_sig or "unknown",
        "recommended_engine": selected["engine_id"] if selected else None,
        "evidence_status": selected["evidence_status"] if selected else "no_measured_data",
        "manual_override_applied": override_applied,
        "manual_override_error": override_error,
        "candidates": candidates,
    }
