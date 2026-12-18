"""Heterogeneous AMD (gfx1100 + gfx906) per-rank plugin resolution and asymmetric EP planner.

Implements ADR-0006 and docs/HETEROGENEOUS-AMD.md Stage B/C software logic:
- Maps each AMD GPU PCI BDF to its exact architecture family and native Radiance kernel library
- Enforces native instruction boundaries on gfx906 (rejects unavailable FP8/BF16 native matrix ops)
- Plans decoupled TP=2 (trunk/KV/hot experts on RDNA3) + EP=N (unequal-VRAM routed experts across
  mixed gfx1100 + gfx906 pools) with non-divisible expert counts and explicit <= 1 GiB/GPU overhead tracking
- Never claims physically_qualified from software simulation alone
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from smoothllm.adapters.base import HostDevice, QualificationTier

DEFAULT_OVERHEAD_RESERVE_BYTES = 1024 * 1024 * 1024  # 1 GiB/GPU baseline (ADR-0004/0006)

# Radiance 2.10.1 kernel plugin mapping per AMD target architecture
AMD_ARCH_KERNEL_PLUGINS: dict[str, dict[str, Any]] = {
    "gfx1100": {
        "family": "gfx110x",
        "wave_size": 32,
        "plugin": "libr3d.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "iq6r", "fp8", "bf16", "fp16", "mxfp4"),
        "supported_kv_dtypes": ("i8", "q8_0", "fp8", "bf16", "f16", "f32"),
        "native_fp8_matrix": True,
        "native_bf16_matrix": True,
    },
    "gfx1101": {
        "family": "gfx110x",
        "wave_size": 32,
        "plugin": "libr3d.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "iq6r", "fp8", "bf16", "fp16", "mxfp4"),
        "supported_kv_dtypes": ("i8", "q8_0", "fp8", "bf16", "f16", "f32"),
        "native_fp8_matrix": True,
        "native_bf16_matrix": True,
    },
    "gfx1103": {
        "family": "gfx110x",
        "wave_size": 32,
        "plugin": "libr3d.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "iq6r", "bf16", "fp16"),
        "supported_kv_dtypes": ("i8", "q8_0", "bf16", "f16", "f32"),
        "native_fp8_matrix": False,
        "native_bf16_matrix": True,
    },
    "gfx1151": {
        "family": "gfx115x",
        "wave_size": 32,
        "plugin": "libhalo.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "iq6r", "fp8", "bf16", "fp16"),
        "supported_kv_dtypes": ("i8", "q8_0", "fp8", "bf16", "f16", "f32"),
        "native_fp8_matrix": True,
        "native_bf16_matrix": True,
    },
    "gfx1201": {
        "family": "gfx120x",
        "wave_size": 32,
        "plugin": "libr4d.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "iq6r", "fp8", "bf16", "fp16", "mxfp4"),
        "supported_kv_dtypes": ("i8", "q8_0", "fp8", "bf16", "f16", "f32"),
        "native_fp8_matrix": True,
        "native_bf16_matrix": True,
    },
    "gfx1030": {
        "family": "gfx103x",
        "wave_size": 32,
        "plugin": "libr2d.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "fp16"),
        "supported_kv_dtypes": ("i8", "q8_0", "f16", "f32"),
        "native_fp8_matrix": False,
        "native_bf16_matrix": False,
    },
    # Vega 20 / Instinct MI50 32 GiB (wave64) - native libv20.so kernels, no native FP8/BF16 matrix ops
    "gfx906": {
        "family": "gfx906",
        "wave_size": 64,
        "plugin": "libv20.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "iq6r", "w8a8", "w4a8", "w2a8", "fp16", "mxfp4"),
        "supported_kv_dtypes": ("i8", "q8_0", "f16", "f32"),
        "native_fp8_matrix": False,
        "native_bf16_matrix": False,
    },
    "gfx908": {
        "family": "cdna",
        "wave_size": 64,
        "plugin": "libcdna.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "bf16", "fp16"),
        "supported_kv_dtypes": ("i8", "q8_0", "bf16", "f16", "f32"),
        "native_fp8_matrix": False,
        "native_bf16_matrix": True,
    },
    "gfx90a": {
        "family": "cdna",
        "wave_size": 64,
        "plugin": "libcdna.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "bf16", "fp16"),
        "supported_kv_dtypes": ("i8", "q8_0", "bf16", "f16", "f32"),
        "native_fp8_matrix": False,
        "native_bf16_matrix": True,
    },
    "gfx942": {
        "family": "cdna",
        "wave_size": 64,
        "plugin": "libcdna.so",
        "supported_quantizations": ("q8_0", "q6_k", "q4_0", "iqr", "fp8", "bf16", "fp16"),
        "supported_kv_dtypes": ("i8", "q8_0", "fp8", "bf16", "f16", "f32"),
        "native_fp8_matrix": True,
        "native_bf16_matrix": True,
    },
}

# Operations forbidden on gfx906 (never emulate missing matrix ISA instructions)
GFX906_UNSUPPORTED_OPS = frozenset({"fp8", "fp8_e4m3", "fp8_e5m2", "bf16", "bf16_mma", "wmma_fp8"})


@dataclass(frozen=True)
class RankPluginBinding:
    rank: int
    device_id: str
    arch: str
    family: str
    wave_size: int
    plugin: str
    role: str  # "trunk_and_experts" | "experts_only"
    assigned_experts: int
    budget_bytes: int
    cache_key: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "device_id": self.device_id,
            "arch": self.arch,
            "family": self.family,
            "wave_size": self.wave_size,
            "plugin": self.plugin,
            "role": self.role,
            "assigned_experts": self.assigned_experts,
            "budget_bytes": self.budget_bytes,
            "cache_key": self.cache_key,
        }


@dataclass(frozen=True)
class HeterogeneousPlan:
    valid: bool
    is_heterogeneous: bool
    tp_ranks: tuple[str, ...]
    ep_ranks: tuple[str, ...]
    rank_bindings: tuple[RankPluginBinding, ...]
    requires_therock_runtime: bool
    qualification_tier: QualificationTier
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "is_heterogeneous": self.is_heterogeneous,
            "tp_size": len(self.tp_ranks),
            "ep_size": len(self.ep_ranks),
            "tp_ranks": list(self.tp_ranks),
            "ep_ranks": list(self.ep_ranks),
            "rank_bindings": [b.to_dict() for b in self.rank_bindings],
            "requires_therock_runtime": self.requires_therock_runtime,
            "qualification_tier": self.qualification_tier,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


def resolve_amd_kernel_plugin(arch: str | None) -> dict[str, Any] | None:
    if not arch:
        return None
    return AMD_ARCH_KERNEL_PLUGINS.get(arch.lower())


def validate_gfx906_operations(
    *,
    quantization: str | None,
    kv_cache_dtype: str,
    requested_ops: tuple[str, ...] = (),
) -> list[str]:
    """Reject ops requiring native hardware instructions absent on gfx906 (Vega 20)."""
    errors: list[str] = []
    if quantization and quantization.lower() in GFX906_UNSUPPORTED_OPS:
        errors.append(
            f"gfx906 (MI50 / Vega 20) does not support native {quantization!r} matrix kernels; "
            "use q8_0, q6_k, iqr, w8a8, or fp16 via libv20.so instead."
        )
    if kv_cache_dtype.lower() in ("fp8", "bf16"):
        errors.append(
            f"gfx906 (MI50 / Vega 20) does not support native {kv_cache_dtype!r} KV cache kernels; "
            "use i8, q8_0, or f16."
        )
    for op in requested_ops:
        if op.lower() in GFX906_UNSUPPORTED_OPS:
            errors.append(f"gfx906 does not support requested native operation {op!r}")
    return errors


def _rank_cache_key(device_arch: str, plugin: str, quantization: str, model_id: str) -> str:
    payload = json.dumps(
        {"arch": device_arch, "plugin": plugin, "quantization": quantization, "model_id": model_id},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def partition_experts_by_capacity(
    *,
    total_experts: int,
    device_available_bytes: list[tuple[str, int]],
    expert_bytes_each: int,
) -> tuple[dict[str, int], list[str]]:
    """Distribute arbitrary (possibly non-divisible) expert counts across unequal VRAM budgets.

    Guarantees:
    - Every expert is assigned to exactly one GPU (sum == total_experts) if aggregate fits.
    - No device exceeds its available byte cap.
    - Deterministic tie-breaking by PCI BDF order.
    """
    if total_experts <= 0:
        return {dev_id: 0 for dev_id, _ in device_available_bytes}, []
    if not device_available_bytes:
        return {}, ["no devices available for expert placement"]

    max_per_dev: list[tuple[str, int]] = []
    for dev_id, avail in device_available_bytes:
        cap = max(0, avail // max(1, expert_bytes_each))
        max_per_dev.append((dev_id, cap))

    total_cap = sum(cap for _, cap in max_per_dev)
    if total_cap < total_experts:
        return (
            {dev_id: 0 for dev_id, _ in device_available_bytes},
            [
                f"insufficient per-device VRAM for {total_experts} resident experts "
                f"(max fit {total_cap} experts at {expert_bytes_each} bytes/expert)"
            ],
        )

    # Proportional allocation clamped to per-device capacity, then largest-remainder distribution
    alloc: dict[str, int] = {}
    remainders: list[tuple[float, int, str]] = []
    assigned = 0
    for idx, (dev_id, cap) in enumerate(max_per_dev):
        exact = (total_experts * cap) / total_cap if total_cap > 0 else 0.0
        base = min(cap, int(exact))
        alloc[dev_id] = base
        assigned += base
        remainders.append((exact - base, -idx, dev_id))

    leftover = total_experts - assigned
    cap_map = dict(max_per_dev)
    for _rem, _neg_idx, dev_id in sorted(remainders, reverse=True):
        if leftover <= 0:
            break
        if alloc[dev_id] < cap_map[dev_id]:
            alloc[dev_id] += 1
            leftover -= 1

    # Fallback pass if clamping prevented full distribution in first pass
    while leftover > 0:
        progressed = False
        for dev_id, cap in max_per_dev:
            if leftover <= 0:
                break
            if alloc[dev_id] < cap:
                alloc[dev_id] += 1
                leftover -= 1
                progressed = True
        if not progressed:
            break

    return alloc, []


def plan_heterogeneous_amd(
    *,
    devices: list[HostDevice],
    installed_kernel_plugins: set[str],
    model_id: str,
    total_experts: int,
    trunk_vram_bytes: int,
    kv_cache_bytes: int,
    total_expert_weight_bytes: int,
    quantization: str | None,
    kv_cache_dtype: str,
    therock_installed: bool = False,
    overhead_per_gpu_bytes: int = DEFAULT_OVERHEAD_RESERVE_BYTES,
    requested_ops: tuple[str, ...] = (),
) -> HeterogeneousPlan:
    """Build per-rank plugin bindings and decoupled TP + EP placement for AMD pools."""
    errors: list[str] = []
    warnings: list[str] = []

    if not devices:
        return HeterogeneousPlan(
            valid=False,
            is_heterogeneous=False,
            tp_ranks=(),
            ep_ranks=(),
            rank_bindings=(),
            requires_therock_runtime=False,
            qualification_tier="upstream_supported",
            errors=("device_pool must contain at least one AMD GPU",),
        )

    families: set[str] = set()
    arches: set[str] = set()
    has_gfx906 = False
    device_specs: list[tuple[HostDevice, dict[str, Any]]] = []

    for dev in devices:
        if dev.vendor != "amd":
            errors.append(
                f"Radiance only supports AMD GPUs; device {dev.device_id} has vendor {dev.vendor!r}"
            )
            continue
        spec = resolve_amd_kernel_plugin(dev.arch)
        if spec is None:
            errors.append(
                f"AMD device {dev.device_id} has unknown or unsupported architecture {dev.arch!r}"
            )
            continue
        plugin = str(spec["plugin"])
        if installed_kernel_plugins and plugin not in installed_kernel_plugins:
            errors.append(
                f"Required Radiance kernel plugin {plugin} for {dev.device_id} ({dev.arch}) is not installed"
            )
        families.add(str(spec["family"]))
        arches.add(str(dev.arch))
        if dev.arch == "gfx906":
            has_gfx906 = True
        device_specs.append((dev, spec))

    is_heterogeneous = len(families) > 1
    if has_gfx906:
        errors.extend(
            validate_gfx906_operations(
                quantization=quantization,
                kv_cache_dtype=kv_cache_dtype,
                requested_ops=requested_ops,
            )
        )
        if not therock_installed:
            warnings.append(
                "gfx906 requires isolated smoothllm-rocm-therock-gfx906 runtime under /opt/smoothllm/therock "
                "(AMD Debian 13 ROCm 10.2 omits gfx906; never spoof with HSA_OVERRIDE_GFX_VERSION)."
            )

    # Decoupled topology: RDNA3/newer cards hold trunk/KV/attention (TP); all cards share EP experts
    if is_heterogeneous:
        trunk_devs = [d for d, _ in device_specs if d.arch != "gfx906"]
        if not trunk_devs:
            trunk_devs = [d for d, _ in device_specs]
    else:
        trunk_devs = [d for d, _ in device_specs]

    tp_ids = tuple(d.device_id for d in trunk_devs)
    ep_ids = tuple(d.device_id for d, _ in device_specs)

    n_tp = max(1, len(trunk_devs))
    trunk_plus_kv_per_tp = (trunk_vram_bytes + kv_cache_bytes) // n_tp

    # Compute remaining VRAM budget on each card for routed experts
    avail_for_experts: list[tuple[str, int]] = []
    for dev, _ in device_specs:
        # Use measured total_vram_bytes if known; if unknown, flag error rather than guessing
        if dev.total_vram_bytes is None:
            errors.append(
                f"Device {dev.device_id} VRAM telemetry is unknown; cannot compute safe per-device placement"
            )
            avail_for_experts.append((dev.device_id, 0))
            continue
        base_budget = dev.free_vram_bytes if dev.free_vram_bytes is not None else dev.total_vram_bytes
        trunk_share = trunk_plus_kv_per_tp if dev.device_id in tp_ids else 0
        rem = base_budget - trunk_share - overhead_per_gpu_bytes
        if rem < 0:
            errors.append(
                f"Device {dev.device_id} ({dev.arch}) lacks VRAM for trunk/KV + overhead "
                f"(needs {trunk_share + overhead_per_gpu_bytes} bytes, has {base_budget} bytes)"
            )
            rem = 0
        avail_for_experts.append((dev.device_id, rem))

    expert_bytes_each = (
        max(1, total_expert_weight_bytes // total_experts)
        if total_experts > 0 and total_expert_weight_bytes > 0
        else 0
    )
    expert_alloc, part_errors = partition_experts_by_capacity(
        total_experts=total_experts,
        device_available_bytes=avail_for_experts,
        expert_bytes_each=expert_bytes_each or 1,
    )
    errors.extend(part_errors)

    bindings: list[RankPluginBinding] = []
    quant_label = (quantization or "native").lower()
    for rank, (dev, spec) in enumerate(device_specs):
        role = "trunk_and_experts" if dev.device_id in tp_ids else "experts_only"
        n_exp = expert_alloc.get(dev.device_id, 0)
        trunk_share = trunk_plus_kv_per_tp if role == "trunk_and_experts" else 0
        budget = trunk_share + (n_exp * expert_bytes_each) + overhead_per_gpu_bytes
        bindings.append(
            RankPluginBinding(
                rank=rank,
                device_id=dev.device_id,
                arch=str(dev.arch),
                family=str(spec["family"]),
                wave_size=int(spec["wave_size"]),
                plugin=str(spec["plugin"]),
                role=role,
                assigned_experts=n_exp,
                budget_bytes=budget,
                cache_key=_rank_cache_key(str(dev.arch), str(spec["plugin"]), quant_label, model_id),
            )
        )

    # Qualification honesty rule (ADR-0006):
    # Homogeneous gfx1100 on production ROCm 10.2 is physically_qualified;
    # any gfx906 or mixed-family configuration stays software_verified/package_built until bare-metal MI50 gate passes.
    if not is_heterogeneous and arches == {"gfx1100"} and not has_gfx906:
        tier: QualificationTier = "physically_qualified"
    elif has_gfx906 and therock_installed:
        tier = "software_verified"
    else:
        tier = "package_built" if installed_kernel_plugins else "upstream_supported"

    return HeterogeneousPlan(
        valid=len(errors) == 0,
        is_heterogeneous=is_heterogeneous,
        tp_ranks=tp_ids,
        ep_ranks=ep_ids,
        rank_bindings=tuple(bindings),
        requires_therock_runtime=has_gfx906,
        qualification_tier=tier,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def evaluate_mi50_expansion_gate(measurements: dict[str, Any]) -> dict[str, Any]:
    """Evaluate docs/HETEROGENEOUS-AMD.md §5 go/no-go criteria before approving extra MI50 cards."""
    checks: list[dict[str, Any]] = []

    def _add(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "status": "pass" if passed else "fail", "detail": detail})

    _add(
        "same_process_hip_abi",
        bool(measurements.get("same_process_hip_abi_passed")),
        "Same-process gfx1100 + gfx906 HIP kernel execution verified without HSA_OVERRIDE_GFX_VERSION",
    )
    _add(
        "p2p_dma_matrix",
        bool(measurements.get("p2p_dma_matrix_passed")),
        "Bidirectional P2P/DMA transfer matrix across all GPU pairs verified",
    )
    _add(
        "determinism_3x",
        bool(measurements.get("determinism_3x_passed")),
        "3-repeat greedy determinism check passed on Qwen4 35B Q8",
    )
    overhead_gib = measurements.get("max_overhead_gib_per_gpu")
    overhead_ok = isinstance(overhead_gib, (int, float)) and overhead_gib <= 1.0
    _add(
        "overhead_budget",
        overhead_ok,
        f"Measured runtime overhead {overhead_gib} GiB/GPU (target <= 1.0 GiB/GPU)",
    )
    _add(
        "long_context_6x512k_q8",
        bool(measurements.get("six_x_512k_q8_passed")),
        "Target 6 x 512K Q8 KV slots functional long-context check passed",
    )
    soak_hours = measurements.get("soak_hours", 0)
    soak_ok = (
        isinstance(soak_hours, (int, float))
        and soak_hours >= 24.0
        and bool(measurements.get("soak_zero_hangs"))
    )
    _add(
        "soak_24h",
        soak_ok,
        f"Soak duration {soak_hours} h with zero AMDKFD hangs (target >= 24 h)",
    )

    all_passed = all(c["status"] == "pass" for c in checks)
    return {
        "approved_for_additional_mi50": all_passed,
        "qualification_tier": "physically_qualified" if all_passed else "software_verified",
        "checks": checks,
    }
