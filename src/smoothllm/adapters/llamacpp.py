"""llama.cpp EngineAdapter with pure-Python GGUF inspection and aimee-native hooks.

Implements ADR-0002 & ADR-0007 for llama.cpp (v1.2.0, GGML_BACKEND_DL=ON):
- Discovers llama-server and dynamic libggml-{cpu-*,vulkan,hip,cuda,sycl}.so plugins
- Reads GGUF v2/v3 headers directly with Python stdlib (zero third-party deps)
- Maps per-slot context explicitly (-c = max_tokens_per_seq * max_num_seqs, -np = max_num_seqs)
- Injects --slot-save-path and emits serve-llamacpp sidecar spec when aimee_native is enabled
"""

from __future__ import annotations

import os
import struct
import subprocess
from pathlib import Path
from typing import Any

from smoothllm.adapters.base import (
    ADAPTER_API_VERSION,
    DEFAULT_OVERHEAD_RESERVE_BYTES,
    ArtifactPrepRequest,
    ArtifactResult,
    CapabilityEntry,
    CapabilityMatrix,
    DeploymentIntent,
    DeviceResourceBreakdown,
    EngineId,
    HostInventory,
    InstallationReport,
    ModelCompatibility,
    ModelRecord,
    QualificationTier,
    ProgressSink,
    RenderedLaunchSpec,
    ResourcePlan,
    RuntimeInstance,
    RuntimeTelemetry,
    ValidationIssue,
    estimate_kv_cache_bytes,
    hash_file_sha256,
    hash_manifest,
    probe_http_health,
)
from smoothllm.aimee import (
    DEFAULT_AIMEE_SLOTS_ROOT,
    DEFAULT_LRU_BANKS,
    AimeeNativePolicy,
    build_aimee_native_bridge_spec,
    match_aimee_native_model,
)
from smoothllm.ram_banks import _expand_cpulist, probe_l3_domains, resolve_ram_bank_env

DEFAULT_LLAMACPP_BIN = Path("/usr/bin/llama-server")
DEFAULT_LLAMACPP_PLUGIN_DIR = Path("/usr/lib/smoothllm/llamacpp")

VALID_LLAMACPP_KV_DTYPES = ("f32", "f16", "bf16", "q8_0", "q4_0")
VALID_LLAMACPP_SPLIT_MODES = ("none", "layer", "row")
SUPPORTED_LLAMACPP_OPTIONS = (
    "max_tokens_per_seq",
    "max_num_seqs",
    "kv_cache_dtype",
    "listen_port",
    "backend",
    "n_gpu_layers",
    "flash_attn",
    "threads",
    "threads_batch",
    "split_mode",
    "tensor_split",
    "batch_size",
    "ubatch_size",
    "cache_reuse",
    "n_cpu_moe",
    "no_mmap",
    "mlock",
    "cont_batching",
    "spec_draft_model",
    "ram_banks",
    "replica_group",
    "aimee_native",
)


def _read_sysfs_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _probe_physical_core_count(root: Path = Path("/")) -> int:
    cpu_dir = root / "sys/devices/system/cpu"
    seen_cores: set[tuple[str, str]] = set()
    if cpu_dir.is_dir():
        for entry in cpu_dir.glob("cpu[0-9]*"):
            if not entry.name[3:].isdigit():
                continue
            pkg = _read_sysfs_text(entry / "topology/physical_package_id")
            core = _read_sysfs_text(entry / "topology/core_id")
            if pkg is not None and core is not None:
                seen_cores.add((pkg, core))
    if seen_cores:
        return len(seen_cores)
    return max(1, (os.cpu_count() or 4) // 2)


def choose_llamacpp_threads(
    *,
    root: Path = Path("/"),
    gpu_offloaded: bool = True,
) -> tuple[int, int]:
    """Select topology-aware (-t, -tb) defaults for llama-server.

    Grounded in bare-metal measurements (docs/PERFORMANCE-PLAN.md §6.12 & docs/CPU-REQUESTS.md):
    - Intel hybrid P+E CPUs: unpinned -t capped at min(16, P-core logical count) beats
      static P-core pinning (+44.6% pp128) and avoids E-core barrier stalls (-t 20..28).
    - Matching -tb == -t cuts two-request CPU latency by ~30% vs. undersized -tb.
    """
    p_raw = _read_sysfs_text(root / "sys/devices/cpu_core/cpus")
    e_raw = _read_sysfs_text(root / "sys/devices/cpu_atom/cpus")
    if p_raw and e_raw:
        p_cpus = _expand_cpulist(p_raw)
        if p_cpus:
            t = max(2, min(16, len(p_cpus)))
            return t, t

    phys = _probe_physical_core_count(root)
    l3_domains = probe_l3_domains(root)
    if gpu_offloaded:
        # Keep host dispatch snappy without oversubscribing memory/OS threads
        t = max(4, min(16, phys))
        if l3_domains and len(l3_domains) >= 4 and len(l3_domains) <= 16:
            t = max(len(l3_domains), min(16, phys // 2))
    else:
        t = max(2, min(32, phys))
    return t, t


def _resolve_visible_device_env(
    *,
    device_pool: tuple[str, ...],
    host: HostInventory,
    backend: str | None,
    installed_backends: tuple[str, ...],
) -> tuple[dict[str, str], str]:
    """Map canonical PCI BDF device_pool entries to unit-scoped visible-device env vars."""
    if not device_pool or not host.devices:
        return {}, (backend or "cpu")

    by_id = host.devices_by_id()
    pool_devs = [by_id[did] for did in device_pool if did in by_id]
    if not pool_devs:
        return {}, (backend or "cpu")

    vendors = {d.vendor for d in pool_devs}
    eff_backend = backend
    if not eff_backend:
        if vendors == {"nvidia"} and "cuda" in installed_backends:
            eff_backend = "cuda"
        elif vendors == {"amd"} and "hip" in installed_backends:
            eff_backend = "hip"
        elif "vulkan" in installed_backends:
            eff_backend = "vulkan"
        elif vendors == {"amd"}:
            eff_backend = "hip"
        elif vendors == {"nvidia"}:
            eff_backend = "cuda"
        else:
            eff_backend = "cpu"

    if eff_backend == "cpu":
        return {}, "cpu"

    env: dict[str, str] = {}
    if eff_backend == "hip":
        amd_order = [d.device_id for d in host.devices if d.vendor == "amd"]
        indices = [str(amd_order.index(d.device_id)) for d in pool_devs if d.device_id in amd_order]
        if indices:
            joined = ",".join(indices)
            env["HIP_VISIBLE_DEVICES"] = joined
            env["ROCR_VISIBLE_DEVICES"] = joined
    elif eff_backend == "cuda":
        nv_order = [d.device_id for d in host.devices if d.vendor == "nvidia"]
        indices = [str(nv_order.index(d.device_id)) for d in pool_devs if d.device_id in nv_order]
        if indices:
            env["CUDA_VISIBLE_DEVICES"] = ",".join(indices)
    elif eff_backend == "vulkan":
        all_gpu_order = [d.device_id for d in host.devices if d.vendor in ("amd", "nvidia", "intel")]
        indices = [str(all_gpu_order.index(d.device_id)) for d in pool_devs if d.device_id in all_gpu_order]
        if indices:
            env["GGML_VK_VISIBLE_DEVICES"] = ",".join(indices)
    return env, eff_backend

_GGUF_MAGIC = b"GGUF"
_GGUF_TYPE_FORMATS: dict[int, str] = {
    0: "<B",  # UINT8
    1: "<b",  # INT8
    2: "<H",  # UINT16
    3: "<h",  # INT16
    4: "<I",  # UINT32
    5: "<i",  # INT32
    6: "<f",  # FLOAT32
    7: "<?",  # BOOL
    10: "<Q",  # UINT64
    11: "<q",  # INT64
    12: "<d",  # FLOAT64
}


def _read_gguf_string(handle: Any) -> str:
    raw_len = handle.read(8)
    if len(raw_len) < 8:
        raise ValueError("unexpected EOF reading GGUF string length")
    (length,) = struct.unpack("<Q", raw_len)
    if length > 16 * 1024 * 1024:
        raise ValueError(f"unreasonable GGUF string length: {length}")
    raw = handle.read(length)
    if len(raw) < length:
        raise ValueError("unexpected EOF reading GGUF string payload")
    return raw.decode("utf-8", errors="replace")


def _read_gguf_value(handle: Any, vtype: int, *, max_array_items: int = 256) -> Any:
    if vtype == 8:  # STRING
        return _read_gguf_string(handle)
    if vtype == 9:  # ARRAY
        hdr = handle.read(12)
        if len(hdr) < 12:
            raise ValueError("unexpected EOF reading GGUF array header")
        elem_type, count = struct.unpack("<IQ", hdr)
        if count <= max_array_items:
            return [_read_gguf_value(handle, elem_type, max_array_items=max_array_items) for _ in range(count)]
        if elem_type in _GGUF_TYPE_FORMATS:
            elem_size = struct.calcsize(_GGUF_TYPE_FORMATS[elem_type])
            handle.seek(elem_size * count, 1)
            return f"<array len={count}>"
        for _ in range(count):
            _read_gguf_value(handle, elem_type, max_array_items=0)
        return f"<array len={count}>"
    fmt = _GGUF_TYPE_FORMATS.get(vtype)
    if not fmt:
        raise ValueError(f"unsupported GGUF value type: {vtype}")
    size = struct.calcsize(fmt)
    raw = handle.read(size)
    if len(raw) < size:
        raise ValueError("unexpected EOF reading GGUF scalar")
    return struct.unpack(fmt, raw)[0]


def read_gguf_metadata(path: Path) -> dict[str, Any]:
    """Parse header and KV metadata from a GGUF v2/v3 file using Python stdlib only."""
    with path.open("rb") as handle:
        magic = handle.read(4)
        if magic != _GGUF_MAGIC:
            raise ValueError(f"not a GGUF file (bad magic {magic!r})")
        hdr = handle.read(20)
        if len(hdr) < 20:
            raise ValueError("truncated GGUF header")
        version, tensor_count, kv_count = struct.unpack("<IQQ", hdr)
        if version not in (2, 3):
            raise ValueError(f"unsupported GGUF version {version}")
        kv: dict[str, Any] = {}
        for _ in range(min(kv_count, 4096)):
            key = _read_gguf_string(handle)
            raw_type = handle.read(4)
            if len(raw_type) < 4:
                raise ValueError("truncated GGUF metadata type")
            (vtype,) = struct.unpack("<I", raw_type)
            val = _read_gguf_value(handle, vtype)
            if not isinstance(val, str) or not val.startswith("<array "):
                kv[key] = val

    arch = str(kv.get("general.architecture") or "")
    normalized: dict[str, Any] = {
        "gguf_version": version,
        "tensor_count": tensor_count,
        "architecture": arch,
        "general.architecture": arch,
        "general.name": kv.get("general.name", ""),
        "format": "gguf",
    }
    if arch:
        for src_suffix, dst_key in (
            ("block_count", "num_hidden_layers"),
            ("embedding_length", "hidden_size"),
            ("attention.head_count", "num_attention_heads"),
            ("attention.head_count_kv", "num_key_value_heads"),
            ("attention.key_length", "head_dim"),
            ("expert_count", "num_local_experts"),
            ("context_length", "max_position_embeddings"),
        ):
            val = kv.get(f"{arch}.{src_suffix}")
            if val is not None:
                normalized[dst_key] = val
    return normalized


class LlamaCppAdapter:
    engine_id: EngineId = "llamacpp"
    adapter_api_version: int = ADAPTER_API_VERSION

    def __init__(
        self,
        *,
        binary_path: Path = DEFAULT_LLAMACPP_BIN,
        plugin_dir: Path = DEFAULT_LLAMACPP_PLUGIN_DIR,
        slots_root: Path = DEFAULT_AIMEE_SLOTS_ROOT,
    ) -> None:
        self.binary_path = binary_path
        self.plugin_dir = plugin_dir
        self.slots_root = slots_root

    def _probe_version(self) -> str:
        if not self.binary_path.is_file():
            return ""
        try:
            proc = subprocess.run(
                [str(self.binary_path), "--version"],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            out = (proc.stdout or proc.stderr or "").strip()
            return out.splitlines()[0] if out else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def probe_installation(self, host: HostInventory) -> InstallationReport:
        installed = self.binary_path.is_file()
        backends: list[str] = []
        plugins: dict[str, tuple[str, ...]] = {}
        if self.plugin_dir.is_dir():
            cpu_variants = tuple(sorted(p.name for p in self.plugin_dir.glob("libggml-cpu*.so*")))
            if cpu_variants:
                backends.append("cpu")
                plugins["cpu"] = cpu_variants
            for name in ("vulkan", "hip", "cuda", "sycl"):
                matches = tuple(sorted(p.name for p in self.plugin_dir.glob(f"libggml-{name}*.so*")))
                if matches:
                    backends.append(name)
                    plugins[name] = matches
        elif installed:
            backends.append("cpu")

        return InstallationReport(
            engine_id="llamacpp",
            installed=installed,
            binary_path=str(self.binary_path),
            version=self._probe_version(),
            binary_sha256=hash_file_sha256(self.binary_path),
            backends=tuple(backends),
            plugins=plugins,
            plugin_manifest_hash=hash_manifest(plugins),
            details={"plugin_dir": str(self.plugin_dir), "backend_dl": bool(plugins)},
        )

    def describe_capabilities(
        self, install: InstallationReport, host: HostInventory
    ) -> CapabilityMatrix:
        entries: list[CapabilityEntry] = []
        highest: QualificationTier = "upstream_supported"

        for dev in host.devices:
            if dev.vendor == "amd" and "hip" in install.backends:
                tier: QualificationTier = (
                    ("physically_qualified" if dev.arch == "gfx1100" else "package_built")
                    if install.installed
                    else "upstream_supported"
                )
                entries.append(
                    CapabilityEntry(
                        engine_id="llamacpp",
                        backend="hip",
                        device_arch=dev.arch or "unknown",
                        feature="gguf_inference",
                        qualification_tier=tier,
                    )
                )
                if tier == "physically_qualified":
                    highest = "physically_qualified"
                elif tier == "package_built" and highest == "upstream_supported":
                    highest = "package_built"
            if "vulkan" in install.backends and dev.vendor in ("amd", "intel", "nvidia"):
                v_tier: QualificationTier = (
                    ("physically_qualified" if dev.arch == "gfx1100" else "software_verified")
                    if install.installed
                    else "upstream_supported"
                )
                entries.append(
                    CapabilityEntry(
                        engine_id="llamacpp",
                        backend="vulkan",
                        device_arch=dev.arch or "unknown",
                        feature="gguf_inference",
                        qualification_tier=v_tier,
                    )
                )
                if highest != "physically_qualified" and v_tier != "upstream_supported":
                    highest = v_tier
            if dev.vendor == "nvidia" and "cuda" in install.backends:
                c_tier: QualificationTier = "software_verified" if install.installed else "upstream_supported"
                entries.append(
                    CapabilityEntry(
                        engine_id="llamacpp",
                        backend="cuda",
                        device_arch=dev.arch or "unknown",
                        feature="gguf_inference",
                        qualification_tier=c_tier,
                    )
                )
                if highest in ("upstream_supported", "package_built") and c_tier == "software_verified":
                    highest = "software_verified"

        if "cpu" in install.backends:
            entries.append(
                CapabilityEntry(
                    engine_id="llamacpp",
                    backend="cpu",
                    device_arch="x86_64",
                    feature="gguf_inference",
                    qualification_tier="package_built" if install.installed else "upstream_supported",
                )
            )
            if install.installed and highest == "upstream_supported":
                highest = "package_built"

        entries.append(
            CapabilityEntry(
                engine_id="llamacpp",
                backend="slot-save-path",
                device_arch="all",
                feature="aimee_native",
                qualification_tier="package_built" if host.aimee_native_installed else "upstream_supported",
                notes="Unmodified llama-server --slot-save-path + aimee-native serve-llamacpp",
            )
        )

        return CapabilityMatrix(
            engine_id="llamacpp",
            adapter_api_version=self.adapter_api_version,
            highest_tier=highest,
            entries=tuple(entries),
            supported_options=SUPPORTED_LLAMACPP_OPTIONS,
            aimee_native_subcommand="serve-llamacpp",
        )

    def inspect_model(
        self, model: ModelRecord, install: InstallationReport, host: HostInventory
    ) -> ModelCompatibility:
        extracted = dict(model.metadata)
        reasons: list[str] = []
        path = Path(model.local_path) if model.local_path else None
        is_gguf = model.format == "gguf" or (path is not None and path.suffix.lower() == ".gguf")

        if path is not None and path.is_file() and is_gguf:
            try:
                gguf_meta = read_gguf_metadata(path)
                extracted.update(gguf_meta)
            except (OSError, ValueError) as exc:
                reasons.append(f"failed to parse GGUF header: {exc}")

        if not is_gguf and extracted.get("format") != "gguf":
            reasons.append("llama.cpp consumes GGUF artifacts; conversion to GGUF is required")

        aimee_match = match_aimee_native_model(
            {**extracted, "architecture": extracted.get("architecture") or model.architecture},
            aimee_native_installed=host.aimee_native_installed,
            engine_id="llamacpp",
        )
        req_pkgs: list[str] = []
        if not install.installed:
            req_pkgs.append("smoothllm-backend-llamacpp")

        return ModelCompatibility(
            engine_id="llamacpp",
            compatible=is_gguf or extracted.get("format") == "gguf",
            qualification_tier="package_built" if install.installed else "upstream_supported",
            requires_conversion=not (is_gguf or extracted.get("format") == "gguf"),
            target_format="gguf",
            aimee_native=aimee_match,
            reasons=tuple(reasons),
            required_packages=tuple(req_pkgs),
            extracted_metadata=extracted,
        )

    def estimate_resources(
        self, intent: DeploymentIntent, model: ModelRecord, host: HostInventory
    ) -> ResourcePlan:
        meta = dict(model.metadata)
        if model.local_path and Path(model.local_path).is_file() and Path(model.local_path).suffix.lower() == ".gguf":
            try:
                meta.update(read_gguf_metadata(Path(model.local_path)))
            except (OSError, ValueError):
                pass
        meta.setdefault("architecture", model.architecture)

        aimee_match = match_aimee_native_model(
            meta,
            aimee_native_installed=host.aimee_native_installed,
            engine_id="llamacpp",
        )
        aimee_policy = AimeeNativePolicy.from_dict(
            intent.aimee_native,
            default_enabled=aimee_match.default_enabled,
        )

        kv_total, confidence = estimate_kv_cache_bytes(
            meta,
            max_tokens_per_seq=intent.max_tokens_per_seq,
            max_num_seqs=intent.max_num_seqs,
            kv_cache_dtype=intent.kv_cache_dtype,
        )
        weight_total = model.size_bytes
        if weight_total <= 0:
            confidence = "unknown"

        n_devs = max(1, len(intent.device_pool))
        per_device: list[DeviceResourceBreakdown] = []
        for dev_id in intent.device_pool:
            dev_weights = weight_total // n_devs
            dev_kv = kv_total // n_devs
            scratch = max(256 * 1024 * 1024, int(dev_weights * 0.04))
            per_device.append(
                DeviceResourceBreakdown(
                    device_id=dev_id,
                    weights_bytes=dev_weights,
                    kv_cache_bytes=dev_kv,
                    scratch_comm_bytes=scratch,
                    overhead_reserve_bytes=DEFAULT_OVERHEAD_RESERVE_BYTES,
                )
            )

        staging_disk = 0
        notes = [
            f"llama-server total context (-c) = {intent.max_tokens_per_seq * intent.max_num_seqs} "
            f"({intent.max_num_seqs} slot(s) x {intent.max_tokens_per_seq} tokens/slot)."
        ]
        if aimee_policy.enabled and aimee_match.supported:
            staging_disk = aimee_match.estimated_slot_snapshot_bytes * DEFAULT_LRU_BANKS
            notes.append(
                f"Aimee Native enabled ({aimee_match.adapter_id}): reserves "
                f"{staging_disk // (1024 * 1024)} MiB disk for up to {DEFAULT_LRU_BANKS} LRU slot snapshots."
            )

        warnings: list[str] = []
        if confidence == "unknown":
            warnings.append("Model size or GGUF KV metadata is incomplete; verify VRAM before launch.")

        return ResourcePlan(
            engine_id="llamacpp",
            per_device=tuple(per_device),
            host_ram_bytes=max(512 * 1024 * 1024, weight_total // 8),
            staging_disk_bytes=staging_disk,
            estimate_confidence=confidence,
            aimee_native_match=aimee_match,
            aimee_native_policy=aimee_policy,
            notes=tuple(notes),
            warnings=tuple(warnings),
        )

    def validate_and_render(
        self,
        intent: DeploymentIntent,
        model: ModelRecord,
        plan: ResourcePlan,
        install: InstallationReport,
        host: HostInventory,
    ) -> RenderedLaunchSpec:
        issues: list[ValidationIssue] = []

        if intent.kv_cache_dtype.lower() not in VALID_LLAMACPP_KV_DTYPES:
            issues.append(
                ValidationIssue(
                    code="unsupported_kv_dtype",
                    field="kv_cache_dtype",
                    message=f"llama.cpp does not support kv_cache_dtype {intent.kv_cache_dtype!r}",
                    alternatives=VALID_LLAMACPP_KV_DTYPES,
                )
            )

        unknown_opts = sorted(set(intent.extra_options.keys()) - set(SUPPORTED_LLAMACPP_OPTIONS))
        for opt in unknown_opts:
            issues.append(
                ValidationIssue(
                    code="unsupported_option",
                    field=opt,
                    message=f"Unsupported llama.cpp option {opt!r}; SmoothLLM never silently drops options.",
                    alternatives=SUPPORTED_LLAMACPP_OPTIONS,
                )
            )

        if intent.backend and install.backends and intent.backend not in install.backends:
            issues.append(
                ValidationIssue(
                    code="backend_not_installed",
                    field="backend",
                    message=f"llama.cpp backend {intent.backend!r} is not installed (available: {list(install.backends)})",
                    alternatives=(f"apt install smoothllm-backend-llamacpp-{intent.backend}", *install.backends),
                )
            )

        if intent.device_pool and host.devices:
            dev_map = host.devices_by_id()
            for dev_id in intent.device_pool:
                if dev_id not in dev_map:
                    issues.append(
                        ValidationIssue(
                            code="unknown_device",
                            field="device_pool",
                            message=f"Device {dev_id!r} not found in host inventory.",
                            alternatives=tuple(dev_map.keys()),
                        )
                    )

        if intent.speculative_method and intent.speculative_method.lower() not in ("ngram", "draft"):
            issues.append(
                ValidationIssue(
                    code="unsupported_speculative_method",
                    field="speculative_method",
                    message=f"llama.cpp does not support speculative_method {intent.speculative_method!r}",
                    alternatives=("ngram", "draft"),
                )
            )

        if "split_mode" in intent.extra_options:
            sm = str(intent.extra_options["split_mode"]).lower()
            if sm not in VALID_LLAMACPP_SPLIT_MODES:
                issues.append(
                    ValidationIssue(
                        code="invalid_option_value",
                        field="split_mode",
                        message=f"Invalid llama.cpp split_mode {sm!r}",
                        alternatives=VALID_LLAMACPP_SPLIT_MODES,
                    )
                )

        tensor_split_csv: str | None = None
        if "tensor_split" in intent.extra_options:
            raw_ts = intent.extra_options["tensor_split"]
            parts = (
                [str(x).strip() for x in raw_ts]
                if isinstance(raw_ts, (list, tuple))
                else [p.strip() for p in str(raw_ts).split(",") if p.strip()]
            )
            try:
                vals = [float(p) for p in parts]
                if not vals or any(v < 0 for v in vals) or sum(vals) <= 0:
                    raise ValueError("must contain positive proportions")
                tensor_split_csv = ",".join(f"{v:g}" for v in vals)
            except (TypeError, ValueError):
                issues.append(
                    ValidationIssue(
                        code="invalid_option_value",
                        field="tensor_split",
                        message=f"Invalid llama.cpp tensor_split {raw_ts!r}; expected positive comma-separated ratios",
                    )
                )

        if intent.speculative_method and intent.speculative_method.lower() == "draft":
            draft_model = str(intent.extra_options.get("spec_draft_model") or "").strip()
            if not draft_model:
                issues.append(
                    ValidationIssue(
                        code="missing_draft_model",
                        field="spec_draft_model",
                        message="speculative_method='draft' requires spec_draft_model path",
                    )
                )

        if plan.aimee_native_policy.enabled and not plan.aimee_native_match.supported:
            issues.append(
                ValidationIssue(
                    code="aimee_native_unsupported_model",
                    field="aimee_native.enabled",
                    message=plan.aimee_native_match.reason,
                    alternatives=("Set aimee_native.enabled=false for standard inference",),
                )
            )

        vis_env, effective_backend = _resolve_visible_device_env(
            device_pool=intent.device_pool,
            host=host,
            backend=intent.backend,
            installed_backends=install.backends,
        )
        by_id = host.devices_by_id()
        pool_devs = (
            [by_id[did] for did in intent.device_pool if did in by_id]
            if intent.device_pool
            else list(host.devices)
        )
        gpu_offloaded = effective_backend != "cpu" and bool(pool_devs)
        auto_t, auto_tb = choose_llamacpp_threads(gpu_offloaded=gpu_offloaded)
        eff_threads = int(intent.extra_options["threads"]) if "threads" in intent.extra_options else auto_t
        eff_threads_batch = (
            int(intent.extra_options["threads_batch"])
            if "threads_batch" in intent.extra_options
            else eff_threads
        )

        total_ctx = intent.max_tokens_per_seq * intent.max_num_seqs
        argv = [
            str(self.binary_path),
            "--model",
            model.local_path or f"/var/lib/smoothllm/models/{model.id}.gguf",
            "--host",
            "127.0.0.1",
            "--port",
            str(intent.listen_port),
            "-c",
            str(total_ctx),
            "-np",
            str(intent.max_num_seqs),
            "--cache-type-k",
            intent.kv_cache_dtype.lower(),
            "--cache-type-v",
            intent.kv_cache_dtype.lower(),
            "-t",
            str(eff_threads),
            "-tb",
            str(eff_threads_batch),
        ]
        if intent.extra_options.get("flash_attn", True):
            argv.append("--flash-attn")
        if "n_gpu_layers" in intent.extra_options:
            argv.extend(["-ngl", str(int(intent.extra_options["n_gpu_layers"]))])
        elif gpu_offloaded:
            argv.extend(["-ngl", "999"])
        if "split_mode" in intent.extra_options:
            argv.extend(["-sm", str(intent.extra_options["split_mode"]).lower()])
        elif len(pool_devs) >= 2 and gpu_offloaded:
            argv.extend(["-sm", "layer"])
        if tensor_split_csv:
            argv.extend(["-ts", tensor_split_csv])
        if "batch_size" in intent.extra_options:
            argv.extend(["-b", str(int(intent.extra_options["batch_size"]))])
        if "ubatch_size" in intent.extra_options:
            argv.extend(["-ub", str(int(intent.extra_options["ubatch_size"]))])
        if "cache_reuse" in intent.extra_options:
            argv.extend(["--cache-reuse", str(int(intent.extra_options["cache_reuse"]))])
        if "n_cpu_moe" in intent.extra_options:
            argv.extend(["--n-cpu-moe", str(int(intent.extra_options["n_cpu_moe"]))])
        if intent.extra_options.get("no_mmap"):
            argv.append("--no-mmap")
        if intent.extra_options.get("mlock"):
            argv.append("--mlock")
        if "cont_batching" in intent.extra_options:
            argv.append("--cont-batching" if intent.extra_options["cont_batching"] else "--no-cont-batching")
        if intent.speculative_method and intent.speculative_method.lower() == "ngram":
            argv.append("--lookup-ngram-min")
            argv.append("3")
        elif intent.speculative_method and intent.speculative_method.lower() == "draft":
            draft_path = str(intent.extra_options.get("spec_draft_model") or "").strip()
            if draft_path:
                argv.extend(["-md", draft_path])

        slot_save_dir: Path | None = None
        bridge_spec: dict[str, Any] | None = None
        if plan.aimee_native_policy.enabled and plan.aimee_native_match.supported and plan.aimee_native_match.adapter_id:
            slot_save_dir = self.slots_root / intent.deployment_id
            argv.extend(["--slot-save-path", str(slot_save_dir)])
            bridge_spec = build_aimee_native_bridge_spec(
                deployment_id=intent.deployment_id,
                engine_id="llamacpp",
                adapter_id=plan.aimee_native_match.adapter_id,
                upstream_port=intent.listen_port,
                policy=plan.aimee_native_policy,
                aimee_native_bin=host.aimee_native_binary,
                slot_save_dir=slot_save_dir,
            )

        env: dict[str, str] = {
            "GGML_BACKEND_SEARCH_PATH": str(self.plugin_dir),
            "MALLOC_ARENA_MAX": "2",
        }
        env.update(vis_env)
        ram_plan, ram_env, ram_err = resolve_ram_bank_env(
            intent.extra_options, total_bytes=plan.host_ram_bytes
        )
        if ram_err:
            issues.append(ValidationIssue(code="invalid_ram_banks", field="ram_banks", message=ram_err))
        else:
            env.update(ram_env)

        has_amd_device = any(d.vendor == "amd" for d in pool_devs)
        if has_amd_device and effective_backend == "hip":
            env["GPU_MAX_ALLOC_PERCENT"] = "100"
            env["GPU_MAX_HEAP_SIZE"] = "100"
            if host.therock_root.is_dir():
                env["LD_LIBRARY_PATH"] = f"{host.therock_root}/lib:{host.therock_root}/lib64"
                env["ROCM_PATH"] = str(host.therock_root)

        eff_split = str(intent.extra_options.get("split_mode") or ("layer" if len(pool_devs) >= 2 and gpu_offloaded else "none")).lower()
        recommended_dpm = (
            "layer_split_high"
            if (has_amd_device and effective_backend == "vulkan" and len(pool_devs) >= 2 and eff_split == "layer")
            else "compute_auto"
        )

        effective = {
            "engine": "llamacpp",
            "backend": effective_backend,
            "per_slot_context": intent.max_tokens_per_seq,
            "max_num_seqs": intent.max_num_seqs,
            "total_context_c_flag": total_ctx,
            "kv_cache_dtype": intent.kv_cache_dtype.lower(),
            "threads": eff_threads,
            "threads_batch": eff_threads_batch,
            "split_mode": eff_split,
            "device_pool": list(intent.device_pool),
            "visible_devices_env": vis_env,
            "recommended_dpm_policy": recommended_dpm,
            "slot_save_path": str(slot_save_dir) if slot_save_dir else None,
            "aimee_native_enabled": bool(bridge_spec),
            "ram_banks": ram_plan["ram_banks"] if ram_plan else None,
            "replica_group": str(intent.extra_options.get("replica_group") or "").strip() or None,
        }

        return RenderedLaunchSpec(
            valid=len(issues) == 0,
            engine_id="llamacpp",
            systemd_unit=f"smoothllm-deploy@{intent.deployment_id}.service",
            argv=tuple(argv),
            env=env,
            config_files={},
            health_url=f"http://127.0.0.1:{intent.listen_port}/health",
            effective_config=effective,
            aimee_native_bridge=bridge_spec,
            issues=tuple(issues),
        )

    def prepare_artifact(
        self,
        req: ArtifactPrepRequest,
        progress: ProgressSink | None = None,
    ) -> ArtifactResult:
        cache_key = hash_manifest(
            {
                "engine": "llamacpp",
                "model_id": req.model.id,
                "local_path": req.model.local_path,
                "quantization": req.quantization,
                "converter_version": req.converter_version,
            }
        )
        is_gguf = req.model.format == "gguf" or req.model.local_path.lower().endswith(".gguf")
        if progress:
            progress(1, 1, "Verified GGUF artifact" if is_gguf else "Planned GGUF conversion")
        if is_gguf:
            return ArtifactResult(
                ready=True,
                engine_id="llamacpp",
                artifact_path=req.model.local_path,
                cache_key=cache_key,
                disk_bytes=req.model.size_bytes,
                converter_argv=(),
                notes=("GGUF model consumed natively without conversion.",),
            )
        out_path = req.target_dir / f"{req.model.id}-{req.quantization}.gguf"
        conv_argv = (
            "/usr/bin/llama-quantize",
            req.model.local_path,
            str(out_path),
            req.quantization,
        )
        return ArtifactResult(
            ready=not req.dry_run,
            engine_id="llamacpp",
            artifact_path=str(out_path),
            cache_key=cache_key,
            disk_bytes=req.model.size_bytes,
            converter_argv=conv_argv,
            notes=("Planned llama.cpp GGUF quantization/conversion.",),
        )

    def probe_runtime(self, instance: RuntimeInstance) -> RuntimeTelemetry:
        ok, code, detail = probe_http_health(instance.health_url)
        an_ok: bool | None = None
        an_code: int | None = None
        if instance.aimee_native_health_url:
            an_ok, an_code, an_detail = probe_http_health(instance.aimee_native_health_url)
            if not an_ok:
                detail = f"{detail}; aimee-native: {an_detail}"
        if ok and (an_ok is None or an_ok):
            readiness = "ready"
        elif ok and an_ok is False:
            readiness = "degraded"
        elif code == 503:
            readiness = "starting"
        else:
            readiness = "stopped"
        return RuntimeTelemetry(
            deployment_id=instance.deployment_id,
            engine_id="llamacpp",
            reachable=ok,
            readiness=readiness,
            health_status_code=code,
            aimee_native_reachable=an_ok,
            aimee_native_status_code=an_code,
            detail=detail,
        )
