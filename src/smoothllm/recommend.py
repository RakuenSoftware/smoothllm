"""Hardware-to-tuple recommendation without force-probing unsupported devices."""

from __future__ import annotations

from typing import Any

# Known PCI device IDs mapped to (vendor_id, gpu_arch, label, tuple_id, requires_proprietary_consent)
# Default AMD ROCm runtime is SmoothLLM's native TheRock stack (smoothllm-rocm-therock + per-arch target package).
KNOWN_PCI_MATCHES: dict[tuple[str, str], dict[str, Any]] = {
    ("0x1002", "0x744c"): {
        "gpu_arch": "gfx1100",
        "label": "AMD Radeon RX 7900 XTX / XT (Navi 31)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx1100",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x7448"): {
        "gpu_arch": "gfx1100",
        "label": "AMD Radeon PRO W7900 (Navi 31)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx1100",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x744a"): {
        "gpu_arch": "gfx1100",
        "label": "AMD Radeon PRO W7800 (Navi 31)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx1100",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x66a1"): {
        "gpu_arch": "gfx906",
        "label": "AMD Instinct MI50 / Radeon VII (Vega 20, 32 GiB)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx906",
            "smoothllm-backend-radiance-v20",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x7550"): {
        "gpu_arch": "gfx1201",
        "label": "AMD Radeon RX 9070 XT / RX 9070 (RDNA4)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx1201",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x1586"): {
        "gpu_arch": "gfx1151",
        "label": "AMD Ryzen AI Max (Strix Halo, RDNA3.5)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx1151",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x73bf"): {
        "gpu_arch": "gfx1030",
        "label": "AMD Radeon RX 6900 XT / 6800 XT / 6800 (Navi 21)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx1030",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x740f"): {
        "gpu_arch": "gfx90a",
        "label": "AMD Instinct MI210 (Aldebaran, CDNA2)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx90a",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x74a1"): {
        "gpu_arch": "gfx942",
        "label": "AMD Instinct MI300X (Aqua Vanjaram, CDNA3)",
        "tuple_id": "smoothllm-0.5-amd-therock",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": [
            "smoothllm-rocm-therock",
            "smoothllm-rocm-therock-gfx942",
            "mesa-vulkan-drivers",
            "firmware-amd-graphics",
        ],
        "requires_proprietary_consent": False,
    },
    ("0x10de", "0x2c02"): {
        "gpu_arch": "sm_120",
        "label": "NVIDIA GeForce RTX 5080 (GB203, Blackwell)",
        "tuple_id": "smoothllm-0.3-rtx5080-cuda-candidate",
        "channel_packages": ["smoothllm-cuda-repo"],
        "runtime_packages": ["nvidia-kernel-open-dkms", "cuda-toolkit-13-5"],
        "requires_proprietary_consent": True,
    },
    ("0x8086", "0x56a0"): {
        "gpu_arch": "xe_anv",
        "label": "Intel Arc A770 (Alchemist)",
        "tuple_id": "smoothllm-0.4-intel-sycl-vulkan-candidate",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": ["mesa-vulkan-drivers", "firmware-intel-graphics"],
        "requires_proprietary_consent": False,
    },
    ("0x8086", "0xe20b"): {
        "gpu_arch": "xe_anv",
        "label": "Intel Arc B580 (Battlemage)",
        "tuple_id": "smoothllm-0.4-intel-sycl-vulkan-candidate",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": ["mesa-vulkan-drivers", "firmware-intel-graphics"],
        "requires_proprietary_consent": False,
    },
}

FALLBACK_TUPLE_ID = "smoothllm-0.1-cpu-vulkan-candidate"


def recommend_tuples(report: dict[str, Any]) -> dict[str, Any]:
    """Recommend candidate SmoothLLM tuples and channel/runtime packages for detected GPUs."""
    devices = report.get("gpus", {}).get("drm_devices", [])
    matches: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    seen_tuples: set[str] = set()
    channel_pkgs: set[str] = set()
    runtime_pkgs: set[str] = set()

    for dev in devices:
        vendor_id = str(dev.get("vendor_id", "")).lower()
        device_id = str(dev.get("device_id", "")).lower()
        key = (vendor_id, device_id)
        if key in KNOWN_PCI_MATCHES:
            info = KNOWN_PCI_MATCHES[key]
            matches.append(
                {
                    "card": dev.get("card"),
                    "vendor_id": vendor_id,
                    "device_id": device_id,
                    "label": info["label"],
                    "gpu_arch": info["gpu_arch"],
                    "tuple_id": info["tuple_id"],
                    "requires_proprietary_consent": info["requires_proprietary_consent"],
                }
            )
            seen_tuples.add(info["tuple_id"])
            channel_pkgs.update(info["channel_packages"])
            runtime_pkgs.update(info["runtime_packages"])
        else:
            unmatched.append(
                {
                    "card": dev.get("card"),
                    "vendor": dev.get("vendor"),
                    "vendor_id": vendor_id,
                    "device_id": device_id,
                    "driver": dev.get("driver"),
                }
            )

    recommended_ids = sorted(seen_tuples)
    if not recommended_ids:
        recommended_ids = [FALLBACK_TUPLE_ID]
        channel_pkgs.add("smoothllm-mesa-backports")
        runtime_pkgs.update(["mesa-vulkan-drivers", "libvulkan1"])

    return {
        "recommended_tuples": recommended_ids,
        "fallback_tuple": FALLBACK_TUPLE_ID,
        "recommended_channel_packages": sorted(channel_pkgs),
        "recommended_runtime_packages": sorted(runtime_pkgs),
        "requires_proprietary_consent": any(
            m["requires_proprietary_consent"] for m in matches
        ),
        "matched_devices": matches,
        "unmatched_devices": unmatched,
    }


_TIER_RANK = {
    "physically_qualified": 4,
    "software_verified": 3,
    "package_built": 2,
    "upstream_supported": 1,
}


def recommend_engine_for_model(
    *,
    model: Any,
    host: Any,
    registry: Any,
    benchmarks: list[dict[str, Any]],
    preference: str = "throughput",
    manual_override: str | None = None,
) -> dict[str, Any]:
    """Recommend an inference engine using observed capabilities and measured benchmarks (M6).

    Strictly separates measured benchmark records from unmeasured capability-only candidates
    and always supports explicit operator manual_override.
    """
    valid_prefs = ("throughput", "latency", "efficiency", "long_context")
    if preference not in valid_prefs:
        raise ValueError(f"preference must be one of {', '.join(valid_prefs)}")

    host_arches = sorted({d.arch for d in host.devices if getattr(d, "arch", None)})
    candidates: list[dict[str, Any]] = []

    for adapter in registry.all():
        install = adapter.probe_installation(host)
        caps = adapter.describe_capabilities(install, host)
        compat = adapter.inspect_model(model, install, host)

        matched_bmk = [
            b
            for b in benchmarks
            if b.get("engine") == adapter.engine_id
            and b.get("model_id") == model.id
            and bool(b.get("measured", True))
            and (not host_arches or not b.get("hardware_arch") or b.get("hardware_arch") in host_arches)
        ]

        best_metrics: dict[str, Any] | None = None
        score = 0.0
        if matched_bmk:
            def _metric_key(rec: dict[str, Any]) -> float:
                m = rec.get("metrics") or {}
                if preference == "latency":
                    ttft = float(m.get("ttft_ms") or 1e9)
                    return -ttft
                if preference == "efficiency":
                    return float(m.get("tok_per_joule") or 0.0)
                if preference == "long_context":
                    return float(m.get("long_ctx_tok_s") or m.get("tg_tok_s") or 0.0)
                return float(m.get("tg_tok_s") or 0.0)

            best_rec = max(matched_bmk, key=_metric_key)
            best_metrics = dict(best_rec.get("metrics") or {})
            score = _metric_key(best_rec)

        evidence_basis = (
            "measured_benchmark" if matched_bmk else "capability_only_no_measurements"
        )
        candidates.append(
            {
                "engine": adapter.engine_id,
                "installed": install.installed,
                "compatible": compat.compatible,
                "requires_conversion": compat.requires_conversion,
                "qualification_tier": caps.highest_tier,
                "aimee_native_supported": compat.aimee_native.supported,
                "aimee_native_default_enabled": compat.aimee_native.default_enabled,
                "evidence_basis": evidence_basis,
                "measured_sample_count": len(matched_bmk),
                "measured_metrics": best_metrics,
                "preference_score": score if matched_bmk else None,
                "reasons": list(compat.reasons),
                "required_packages": list(compat.required_packages),
            }
        )

    def _rank_key(c: dict[str, Any]) -> tuple[int, int, float, int]:
        return (
            1 if c["compatible"] else 0,
            1 if c["evidence_basis"] == "measured_benchmark" else 0,
            float(c["preference_score"] if c["preference_score"] is not None else -1e12),
            _TIER_RANK.get(c["qualification_tier"], 0),
        )

    ranked = sorted(candidates, key=_rank_key, reverse=True)
    recommended = ranked[0]["engine"] if ranked else None
    selected = manual_override if manual_override else recommended
    if manual_override and manual_override not in {c["engine"] for c in ranked}:
        raise ValueError(f"unknown manual_override engine {manual_override!r}")

    has_measured = any(c["evidence_basis"] == "measured_benchmark" for c in ranked)
    return {
        "model_id": model.id,
        "preference": preference,
        "host_arches": host_arches,
        "recommended_engine": recommended,
        "selected_engine": selected,
        "manual_override_applied": bool(manual_override),
        "has_measured_evidence": has_measured,
        "notice": (
            "Recommendation backed by measured benchmark records."
            if has_measured
            else "No measured benchmark data recorded yet for this model/hardware; ranked by observed capability tier only."
        ),
        "candidates": ranked,
    }
