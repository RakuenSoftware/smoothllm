"""Smoothinfer EngineAdapter with heterogeneous multi-vendor/NPU support and 3-slot aimee-native banks.

Implements ADR-0002 & ADR-0007 for RakuenSoftware/Smoothinfer:
- Discovers smoothinfer binary and dynamic libsi_{vulkan,hip,cuda,xdna,xpu,intel_npu}.so plugins
- Supports all 7 universal model formats natively with zero conversion (GGUF, Safetensors,
  RAD, Basalt, Strata, ONNX, PyTorch)
- Supports homogeneous, mixed-ISA AMD (gfx1100 + gfx906), cross-vendor GPU+CPU, and
  DMA-BUF zero-copy APU/NPU (--npu-hybrid / --apu-hybrid) topologies
- Emits zero-TCP-overhead --unix-socket IPC paths for smoothllm-gateway alongside loopback TCP
- Wires true 3-slot chained native banks (Slot 0 persona, Slot 1 native tools, Slot 2 out-of-prompt)
  via aimee-native serve-smoothinfer
"""

from __future__ import annotations

import os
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
    HostDevice,
    HostInventory,
    InstallationReport,
    ModelCompatibility,
    ModelRecord,
    ProgressSink,
    QualificationTier,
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
    AimeeNativePolicy,
    build_aimee_native_bridge_spec,
    match_aimee_native_model,
)
from smoothllm.ram_banks import resolve_ram_bank_env
from smoothllm.smoothinfer import (
    DEFAULT_SMOOTHINFER_BACKENDS_DIR,
    DEFAULT_SMOOTHINFER_BIN,
    DEFAULT_SMOOTHINFER_RUN_DIR,
    PLUGIN_TO_BACKEND as _PLUGIN_TO_BACKEND,
    SUPPORTED_SMOOTHINFER_FORMATS,
    VALID_SMOOTHINFER_KV_DTYPES,
    choose_smoothinfer_cpu_threads as _choose_cpu_threads,
    discover_smoothinfer_installation,
    normalize_smoothinfer_kv_dtype,
)
SUPPORTED_SMOOTHINFER_OPTIONS = (
    "max_tokens_per_seq",
    "max_num_seqs",
    "kv_cache_dtype",
    "listen_port",
    "backend",
    "devices_use",
    "prefill_devices",
    "decode_devices",
    "max_batch_size",
    "prefill_chunk",
    "split",
    "tp",
    "auto_parallel",
    "npu_hybrid",
    "npu_prefill_thresh",
    "apu_hybrid",
    "apu_cpu_frac",
    "max_kv_slots",
    "unix_socket",
    "mtp",
    "draft_model",
    "draft_devices",
    "draft_k",
    "embed_model",
    "embed_devices",
    "lora",
    "lora_merge",
    "cvec",
    "mmproj",
    "threads",
    "ram_banks",
    "replica_group",
    "aimee_native",
)




def _detect_model_format(model: ModelRecord) -> str:
    fmt = model.format.strip().lower()
    if fmt in SUPPORTED_SMOOTHINFER_FORMATS:
        return fmt
    lp = model.local_path.lower()
    for ext, mapped in (
        (".gguf", "gguf"),
        (".safetensors", "safetensors"),
        (".rad", "rad"),
        (".basalt", "basalt"),
        (".strata", "strata"),
        (".onnx", "onnx"),
        (".pt", "pytorch"),
        (".pth", "pytorch"),
        (".bin", "pytorch"),
    ):
        if lp.endswith(ext):
            return mapped
    return fmt or "gguf"


def _choose_backend_for_device(
    dev: HostDevice,
    *,
    requested_backend: str | None,
    installed_backends: set[str],
) -> str:
    if requested_backend and requested_backend.lower() != "auto":
        return requested_backend.lower()
    if dev.vendor == "amd":
        if "hip" in installed_backends:
            return "hip"
        if "vulkan" in installed_backends:
            return "vulkan"
        return "hip"
    if dev.vendor == "nvidia":
        if "cuda" in installed_backends:
            return "cuda"
        if "vulkan" in installed_backends:
            return "vulkan"
        return "cuda"
    if dev.vendor == "intel":
        if "xpu" in installed_backends:
            return "xpu"
        if "vulkan" in installed_backends:
            return "vulkan"
        return "vulkan"
    return "cpu"





class SmoothinferAdapter:
    engine_id: EngineId = "smoothinfer"
    adapter_api_version: int = ADAPTER_API_VERSION

    def __init__(
        self,
        *,
        binary_path: Path = DEFAULT_SMOOTHINFER_BIN,
        backends_dir: Path = DEFAULT_SMOOTHINFER_BACKENDS_DIR,
        run_dir: Path = DEFAULT_SMOOTHINFER_RUN_DIR,
    ) -> None:
        self.binary_path = binary_path
        self.backends_dir = backends_dir
        self.run_dir = run_dir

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
        inst = discover_smoothinfer_installation(
            binary_path=self.binary_path,
            backends_dir=self.backends_dir,
        )
        plugins = {"backends": tuple(inst["plugins"])}
        return InstallationReport(
            engine_id="smoothinfer",
            installed=bool(inst["installed"]),
            binary_path=str(inst["binary_path"]),
            version=str(inst["version"]),
            binary_sha256=hash_file_sha256(self.binary_path),
            backends=tuple(inst["backends"]),
            plugins=plugins,
            plugin_manifest_hash=hash_manifest(plugins),
            details={
                "backends_dir": str(inst["backends_dir"]),
                "therock_installed": host.therock_root.is_dir(),
                "native_banks_3slot": True,
                "unix_socket_supported": True,
                "nvfp4_kv_cache": True,
                "xdna_kernels_present": bool(inst["xdna_kernels_present"]),
                "supported_formats": list(SUPPORTED_SMOOTHINFER_FORMATS),
            },
        )

    def describe_capabilities(
        self, install: InstallationReport, host: HostInventory
    ) -> CapabilityMatrix:
        entries: list[CapabilityEntry] = []
        installed_backends = set(install.backends)
        highest: QualificationTier = "upstream_supported"

        def _bump(tier: QualificationTier) -> None:
            nonlocal highest
            order = {
                "upstream_supported": 1,
                "package_built": 2,
                "software_verified": 3,
                "physically_qualified": 4,
            }
            if order[tier] > order[highest]:
                highest = tier

        # CPU SIMD built-in backend
        cpu_tier: QualificationTier = "package_built" if install.installed else "upstream_supported"
        entries.append(
            CapabilityEntry(
                engine_id="smoothinfer",
                backend="cpu",
                device_arch="x86_64",
                feature="cpu_simd_avx2_avx512_vnni",
                qualification_tier=cpu_tier,
                notes="Built-in CPU SIMD backend with 32-core fused MoE FFN and zero-alloc GQA decode",
            )
        )
        _bump(cpu_tier)

        amd_arches: set[str] = set()
        vendors: set[str] = set()
        for dev in host.devices:
            vendors.add(dev.vendor)
            arch = str(dev.arch or dev.vendor)
            if dev.vendor == "amd":
                amd_arches.add(arch)
                has_hip = install.installed and "hip" in installed_backends
                has_vk = install.installed and "vulkan" in installed_backends
                hip_tier: QualificationTier = (
                    "software_verified"
                    if (has_hip and arch in {"gfx1100", "gfx1103", "gfx906", "gfx1201"})
                    else ("package_built" if has_hip else "upstream_supported")
                )
                entries.append(
                    CapabilityEntry(
                        engine_id="smoothinfer",
                        backend="hip",
                        device_arch=arch,
                        feature="hip_graph_2stream_overlap",
                        qualification_tier=hip_tier,
                        notes="Multi-ISA HIP backend (2-stream MoE||shared-expert graph overlap, NVFP4/MXFP4/Q8_0)",
                    )
                )
                _bump(hip_tier)
                vk_tier: QualificationTier = "software_verified" if has_vk else "upstream_supported"
                entries.append(
                    CapabilityEntry(
                        engine_id="smoothinfer",
                        backend="vulkan",
                        device_arch=arch,
                        feature="vulkan_compute",
                        qualification_tier=vk_tier,
                        notes="Vulkan 1.3 SPIR-V compute backend with WMMA & NVFP4 KV cache",
                    )
                )
                _bump(vk_tier)
            elif dev.vendor == "nvidia":
                has_cuda = install.installed and "cuda" in installed_backends
                cuda_tier: QualificationTier = "software_verified" if has_cuda else "upstream_supported"
                entries.append(
                    CapabilityEntry(
                        engine_id="smoothinfer",
                        backend="cuda",
                        device_arch=arch,
                        feature="cuda_graphs_tc_fa2",
                        qualification_tier=cuda_tier,
                        notes="CUDA Graphs + Tensor Core FA2 + Blackwell FP4/MXFP8 kernels",
                    )
                )
                _bump(cuda_tier)
            elif dev.vendor == "intel":
                has_vk = install.installed and "vulkan" in installed_backends
                vk_tier = "package_built" if has_vk else "upstream_supported"
                entries.append(
                    CapabilityEntry(
                        engine_id="smoothinfer",
                        backend="vulkan",
                        device_arch=arch,
                        feature="vulkan_compute",
                        qualification_tier=vk_tier,
                        notes="Intel GPU compute via Vulkan (and experimental SYCL XPU plugin)",
                    )
                )
                _bump(vk_tier)

        if len(amd_arches) > 1 or len(vendors) > 1:
            het_tier: QualificationTier = "software_verified" if install.installed else "upstream_supported"
            entries.append(
                CapabilityEntry(
                    engine_id="smoothinfer",
                    backend="heterogeneous",
                    device_arch="+".join(sorted(amd_arches or vendors)),
                    feature="hetero_tp_pp_auto_parallel",
                    qualification_tier=het_tier,
                    notes="Weighted Heterogeneous TP / Asymmetric PP across mixed-ISA and cross-vendor devices",
                )
            )
            _bump(het_tier)

        if "xdna" in installed_backends:
            entries.append(
                CapabilityEntry(
                    engine_id="smoothinfer",
                    backend="xdna",
                    device_arch="npu1",
                    feature="xdna_npu_hybrid_dmabuf",
                    qualification_tier="software_verified" if install.installed else "upstream_supported",
                    notes="AMD XDNA AIE2 NPU zero-copy DMA-BUF prefill offload (--npu-hybrid)",
                )
            )
            _bump("software_verified" if install.installed else "upstream_supported")

        an_tier: QualificationTier = (
            "software_verified"
            if (host.aimee_native_installed and install.installed)
            else ("package_built" if host.aimee_native_installed else "upstream_supported")
        )
        entries.append(
            CapabilityEntry(
                engine_id="smoothinfer",
                backend="native-banks",
                device_arch="any",
                feature="aimee_native_3slot",
                qualification_tier=an_tier,
                notes="True 3-slot chained native banks (Slot 0 persona -> Slot 1 tools -> Slot 2 out-of-prompt) via aimee-native serve-smoothinfer",
            )
        )
        _bump(an_tier)

        return CapabilityMatrix(
            engine_id="smoothinfer",
            adapter_api_version=self.adapter_api_version,
            highest_tier=highest,
            entries=tuple(entries),
            supported_options=SUPPORTED_SMOOTHINFER_OPTIONS,
            aimee_native_subcommand="serve-smoothinfer",
        )

    def inspect_model(
        self, model: ModelRecord, install: InstallationReport, host: HostInventory
    ) -> ModelCompatibility:
        meta = dict(model.metadata)
        meta.setdefault("architecture", model.architecture)
        fmt = _detect_model_format(model)
        supported_fmt = fmt in SUPPORTED_SMOOTHINFER_FORMATS
        reasons: list[str] = []
        if not supported_fmt:
            reasons.append(
                f"Smoothinfer natively loads {', '.join(SUPPORTED_SMOOTHINFER_FORMATS)}; format {fmt!r} is unrecognized."
            )

        aimee_match = match_aimee_native_model(
            meta,
            aimee_native_installed=host.aimee_native_installed,
            engine_id="smoothinfer",
        )

        installed_backends = set(install.backends)
        req_pkgs: list[str] = []
        if not install.installed:
            req_pkgs.append("smoothllm-backend-smoothinfer")
        for dev in host.devices:
            if dev.vendor == "amd" and "hip" not in installed_backends:
                if "smoothllm-backend-smoothinfer-hip" not in req_pkgs:
                    req_pkgs.append("smoothllm-backend-smoothinfer-hip")
            elif dev.vendor == "nvidia" and "cuda" not in installed_backends:
                if "smoothllm-backend-smoothinfer-cuda" not in req_pkgs:
                    req_pkgs.append("smoothllm-backend-smoothinfer-cuda")
            elif dev.vendor == "intel" and "vulkan" not in installed_backends:
                if "smoothllm-backend-smoothinfer-vulkan" not in req_pkgs:
                    req_pkgs.append("smoothllm-backend-smoothinfer-vulkan")

        tier: QualificationTier = (
            "software_verified"
            if (install.installed and supported_fmt)
            else "upstream_supported"
        )
        return ModelCompatibility(
            engine_id="smoothinfer",
            compatible=supported_fmt,
            qualification_tier=tier,
            requires_conversion=False,
            target_format=fmt if supported_fmt else "gguf",
            aimee_native=aimee_match,
            reasons=tuple(reasons),
            required_packages=tuple(req_pkgs),
            extracted_metadata=meta,
        )

    def estimate_resources(
        self, intent: DeploymentIntent, model: ModelRecord, host: HostInventory
    ) -> ResourcePlan:
        meta = dict(model.metadata)
        meta.setdefault("architecture", model.architecture)
        aimee_match = match_aimee_native_model(
            meta,
            aimee_native_installed=host.aimee_native_installed,
            engine_id="smoothinfer",
        )
        aimee_policy = AimeeNativePolicy.from_dict(
            intent.aimee_native,
            default_enabled=aimee_match.default_enabled,
        )

        norm_kv = normalize_smoothinfer_kv_dtype(intent.kv_cache_dtype) or "i8"
        kv_total, confidence = estimate_kv_cache_bytes(
            meta,
            max_tokens_per_seq=intent.max_tokens_per_seq,
            max_num_seqs=intent.max_num_seqs,
            kv_cache_dtype=norm_kv,
        )
        weight_total = model.size_bytes
        if weight_total <= 0:
            confidence = "unknown"

        num_experts = int(
            meta.get("num_local_experts") or meta.get("expert_count") or meta.get("num_experts") or 0
        )
        is_moe = num_experts > 1
        trunk_bytes = int(weight_total * 0.22) if is_moe else weight_total
        expert_bytes = weight_total - trunk_bytes if is_moe else 0

        recurrent_total = (
            int(meta.get("num_hidden_layers", 48)) * 4 * 1024 * 1024 * intent.max_num_seqs
            if aimee_match.is_hybrid_deltanet or meta.get("has_gated_deltanet") or meta.get("has_deltanet")
            else 0
        )

        native_bank_bytes_total = 0
        if aimee_policy.enabled and aimee_match.supported:
            # True 3-slot native banks: Slot 0 (persona) + Slot 1 (tools) + multi-session slots
            native_bank_bytes_total = aimee_match.recommended_prefix_cache_mib * 1024 * 1024

        dev_map = host.devices_by_id()
        pool = list(intent.device_pool)
        per_device: list[DeviceResourceBreakdown] = []
        notes: list[str] = []
        warnings: list[str] = []

        if pool:
            # Weight split proportional to known VRAM when heterogeneous, else even
            vrams = [
                (dev_map[d].total_vram_bytes if d in dev_map else None)
                for d in pool
            ]
            if all(isinstance(v, int) and v > 0 for v in vrams):
                total_pool_vram = sum(int(v) for v in vrams if v is not None)
                ratios = [int(v) / total_pool_vram for v in vrams if v is not None]
            else:
                ratios = [1.0 / len(pool)] * len(pool)

            for dev_id, ratio in zip(pool, ratios):
                per_device.append(
                    DeviceResourceBreakdown(
                        device_id=dev_id,
                        weights_bytes=int(trunk_bytes * ratio),
                        resident_experts_bytes=int(expert_bytes * ratio),
                        kv_cache_bytes=int(kv_total * ratio),
                        recurrent_state_bytes=int(recurrent_total * ratio),
                        native_bank_cache_bytes=int(native_bank_bytes_total * ratio),
                        scratch_comm_bytes=256 * 1024 * 1024,
                        overhead_reserve_bytes=DEFAULT_OVERHEAD_RESERVE_BYTES,
                    )
                )
        else:
            notes.append("No GPU devices selected; Smoothinfer will execute on built-in CPU SIMD backend (cpu:0).")

        if aimee_policy.enabled and aimee_match.supported:
            notes.append(
                f"Aimee Native 3-slot chained banks enabled ({aimee_match.adapter_id}) via serve-smoothinfer."
            )
        if confidence == "unknown":
            warnings.append("Model size or architecture KV metadata is incomplete; verify VRAM before launch.")

        host_ram = (
            max(1024 * 1024 * 1024, weight_total + kv_total + recurrent_total)
            if not pool
            else max(1024 * 1024 * 1024, weight_total // 8 + native_bank_bytes_total // 2)
        )
        return ResourcePlan(
            engine_id="smoothinfer",
            per_device=tuple(per_device),
            host_ram_bytes=host_ram,
            staging_disk_bytes=0,  # Zero-conversion universal loader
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

        norm_kv = normalize_smoothinfer_kv_dtype(intent.kv_cache_dtype)
        if norm_kv is None:
            issues.append(
                ValidationIssue(
                    code="unsupported_kv_dtype",
                    field="kv_cache_dtype",
                    message=f"Smoothinfer does not support kv_cache_dtype {intent.kv_cache_dtype!r}",
                    alternatives=VALID_SMOOTHINFER_KV_DTYPES,
                )
            )
            norm_kv = "i8"

        valid_spec_methods = ("mtp", "draft_model", "gemma4_assistant", "dflash2")
        if intent.speculative_method is not None and intent.speculative_method.lower() not in valid_spec_methods:
            issues.append(
                ValidationIssue(
                    code="unsupported_speculative_method",
                    field="speculative_method",
                    message=f"Smoothinfer does not support speculative_method {intent.speculative_method!r}",
                    alternatives=valid_spec_methods,
                )
            )

        unknown_opts = sorted(set(intent.extra_options.keys()) - set(SUPPORTED_SMOOTHINFER_OPTIONS))
        for opt in unknown_opts:
            issues.append(
                ValidationIssue(
                    code="unsupported_option",
                    field=opt,
                    message=f"Unsupported Smoothinfer option {opt!r}; SmoothLLM never silently drops options.",
                    alternatives=SUPPORTED_SMOOTHINFER_OPTIONS,
                )
            )

        dev_map = host.devices_by_id()
        pool_devs: list[HostDevice] = []
        for dev_id in intent.device_pool:
            dev = dev_map.get(dev_id)
            if dev is None:
                issues.append(
                    ValidationIssue(
                        code="unknown_device",
                        field="device_pool",
                        message=f"Device {dev_id!r} not found in host inventory.",
                        alternatives=tuple(dev_map.keys()),
                    )
                )
            else:
                pool_devs.append(dev)

        installed_backends = set(install.backends)
        requested_backend = intent.backend.lower() if intent.backend else None
        if requested_backend and requested_backend not in ("auto", "cpu", "vulkan", "hip", "cuda", "xdna", "xpu", "intel_npu"):
            issues.append(
                ValidationIssue(
                    code="unsupported_backend",
                    field="backend",
                    message=f"Unsupported Smoothinfer backend {intent.backend!r}",
                    alternatives=("auto", "hip", "cuda", "vulkan", "cpu", "xdna", "xpu", "intel_npu"),
                )
            )

        # Build deterministic --devices-use string
        explicit_devices_use = intent.extra_options.get("devices_use")
        used_backends: set[str] = set()
        if explicit_devices_use:
            devices_use_str = str(explicit_devices_use).strip()
            for tok in devices_use_str.split(","):
                if ":" in tok:
                    used_backends.add(tok.split(":", 1)[0].strip().lower())
        elif pool_devs:
            per_backend_idx: dict[str, int] = {}
            mapped: list[str] = []
            for dev in pool_devs:
                b = _choose_backend_for_device(
                    dev,
                    requested_backend=requested_backend,
                    installed_backends=installed_backends,
                )
                idx = per_backend_idx.get(b, 0)
                per_backend_idx[b] = idx + 1
                used_backends.add(b)
                mapped.append(f"{b}:{idx}")
            devices_use_str = ",".join(mapped)
        else:
            used_backends.add("cpu")
            devices_use_str = "cpu:0"

        # Validate disaggregated prefill/decode pairing
        prefill_devs = intent.extra_options.get("prefill_devices")
        decode_devs = intent.extra_options.get("decode_devices")
        if bool(prefill_devs) != bool(decode_devs):
            issues.append(
                ValidationIssue(
                    code="disagg_requires_pair",
                    field="prefill_devices",
                    message="Smoothinfer disaggregated mode requires both prefill_devices and decode_devices.",
                )
            )

        # Validate numeric performance options
        max_batch_size = int(intent.extra_options.get("max_batch_size", max(1, intent.max_num_seqs)))
        if max_batch_size < 1:
            issues.append(
                ValidationIssue(
                    code="invalid_max_batch_size",
                    field="max_batch_size",
                    message="max_batch_size must be >= 1.",
                )
            )
        prefill_chunk = int(intent.extra_options.get("prefill_chunk", 512))
        if prefill_chunk < 32:
            issues.append(
                ValidationIssue(
                    code="invalid_prefill_chunk",
                    field="prefill_chunk",
                    message="prefill_chunk must be >= 32.",
                )
            )

        an_active = plan.aimee_native_policy.enabled and plan.aimee_native_match.supported
        default_kv_slots = max(12, intent.max_num_seqs + (4 if an_active else 2))
        max_kv_slots = int(intent.extra_options.get("max_kv_slots", default_kv_slots))
        if max_kv_slots < 1:
            issues.append(
                ValidationIssue(
                    code="invalid_max_kv_slots",
                    field="max_kv_slots",
                    message="max_kv_slots must be >= 1.",
                )
            )

        # MTP speculative draft depth (auto-enable depth 3 for single-slot Qwen4-35B-A3B unless overridden)
        mtp_opt = intent.extra_options.get("mtp")
        if mtp_opt is None:
            if (
                plan.aimee_native_match.adapter_id == "qwen4-35b-a3b"
                and intent.max_num_seqs == 1
            ):
                mtp_depth = 3
            else:
                mtp_depth = 0
        else:
            mtp_depth = int(mtp_opt)
            if mtp_depth < 0 or mtp_depth > 5:
                issues.append(
                    ValidationIssue(
                        code="invalid_mtp",
                        field="mtp",
                        message="Smoothinfer mtp depth must be between 0 and 5.",
                    )
                )

        ram_plan, ram_env, ram_err = resolve_ram_bank_env(
            intent.extra_options,
            total_bytes=plan.host_ram_bytes,
        )
        if ram_err:
            issues.append(
                ValidationIssue(
                    code="invalid_ram_banks",
                    field="ram_banks",
                    message=ram_err,
                )
            )

        # Unix Domain Socket path for zero-TCP local IPC (default on unless explicitly disabled)
        raw_uds = intent.extra_options.get("unix_socket")
        if raw_uds is False or raw_uds == "":
            unix_socket_path: str | None = None
        elif isinstance(raw_uds, str) and raw_uds.strip():
            unix_socket_path = raw_uds.strip()
        else:
            unix_socket_path = str(self.run_dir / f"smoothinfer-{intent.deployment_id}.sock")

        model_path = model.local_path or f"/var/lib/smoothllm/models/{model.id}"
        backends_dir = str(install.details.get("backends_dir") or self.backends_dir)

        argv: list[str] = [
            str(self.binary_path),
            "--serve",
            "--model",
            model_path,
            "--alias",
            intent.alias,
            "--host",
            "127.0.0.1",
            "--port",
            str(intent.listen_port),
            "--backends-dir",
            backends_dir,
            "--devices-use",
            devices_use_str,
            "--max-seq-len",
            str(intent.max_tokens_per_seq),
            "--max-batch-size",
            str(max_batch_size),
            "--prefill-chunk",
            str(prefill_chunk),
            "--max-kv-slots",
            str(max_kv_slots),
            "--kv-dtype",
            norm_kv,
        ]
        if unix_socket_path:
            argv.extend(["--unix-socket", unix_socket_path])

        # Parallelism flags for multi-device pools
        multi_gpu = len(pool_devs) >= 2
        pool_arches = {d.arch for d in pool_devs if d.arch}
        pool_vendors = {d.vendor for d in pool_devs}
        is_hetero = len(pool_arches) > 1 or len(pool_vendors) > 1
        if intent.extra_options.get("tp"):
            argv.append("--tp")
        elif intent.extra_options.get("auto_parallel") or (multi_gpu and is_hetero):
            argv.append("--auto-parallel")
        elif multi_gpu and not prefill_devs and not intent.extra_options.get("split"):
            argv.append("--tp")

        if intent.extra_options.get("split"):
            argv.extend(["--split", str(intent.extra_options["split"])])
        if prefill_devs and decode_devs:
            argv.extend(
                [
                    "--prefill-devices",
                    str(prefill_devs),
                    "--decode-devices",
                    str(decode_devs),
                ]
            )
        if mtp_depth > 0:
            argv.extend(["--mtp", str(mtp_depth)])
        if intent.extra_options.get("npu_hybrid"):
            argv.append("--npu-hybrid")
            if intent.extra_options.get("npu_prefill_thresh") is not None:
                argv.extend(["--npu-prefill-thresh", str(int(intent.extra_options["npu_prefill_thresh"]))])
        if intent.extra_options.get("apu_hybrid"):
            argv.append("--apu-hybrid")
            if intent.extra_options.get("apu_cpu_frac") is not None:
                argv.extend(["--apu-cpu-frac", str(float(intent.extra_options["apu_cpu_frac"]))])
        if intent.extra_options.get("draft_model"):
            argv.extend(["--draft-model", str(intent.extra_options["draft_model"])])
            if intent.extra_options.get("draft_devices"):
                argv.extend(["--draft-devices", str(intent.extra_options["draft_devices"])])
            if intent.extra_options.get("draft_k") is not None:
                argv.extend(["--draft-k", str(int(intent.extra_options["draft_k"]))])
        if intent.extra_options.get("embed_model"):
            argv.extend(["--embed-model", str(intent.extra_options["embed_model"])])
            if intent.extra_options.get("embed_devices"):
                argv.extend(["--embed-devices", str(intent.extra_options["embed_devices"])])
        if intent.extra_options.get("lora"):
            argv.extend(["--lora", str(intent.extra_options["lora"])])
            if intent.extra_options.get("lora_merge"):
                argv.append("--lora-merge")
        if intent.extra_options.get("cvec"):
            argv.extend(["--cvec", str(intent.extra_options["cvec"])])
        if intent.extra_options.get("mmproj"):
            argv.extend(["--mmproj", str(intent.extra_options["mmproj"])])

        threads = int(intent.extra_options.get("threads", _choose_cpu_threads()))
        env: dict[str, str] = {
            "SMOOTHINFER_BACKENDS_DIR": backends_dir,
            "SI_CPU_THREADS": str(max(1, threads)),
            "MALLOC_ARENA_MAX": "2",
            **ram_env,
        }
        if "hip" in used_backends:
            env["GPU_MAX_ALLOC_PERCENT"] = "100"
            env["GPU_MAX_HEAP_SIZE"] = "100"
            if host.therock_root.is_dir():
                env["ROCM_PATH"] = str(host.therock_root)
                env["LD_LIBRARY_PATH"] = f"{host.therock_root}/lib:{host.therock_root}/lib64"

        bridge: dict[str, Any] | None = None
        if an_active and plan.aimee_native_match.adapter_id:
            bridge = build_aimee_native_bridge_spec(
                deployment_id=intent.deployment_id,
                engine_id="smoothinfer",
                adapter_id=plan.aimee_native_match.adapter_id,
                upstream_port=intent.listen_port,
                policy=plan.aimee_native_policy,
                aimee_native_bin=host.aimee_native_binary,
            )

        effective = {
            "backend": ",".join(sorted(used_backends)),
            "devices_use": devices_use_str,
            "max_seq_len": intent.max_tokens_per_seq,
            "max_batch_size": max_batch_size,
            "prefill_chunk": prefill_chunk,
            "max_kv_slots": max_kv_slots,
            "kv_cache_dtype": norm_kv,
            "unix_socket": unix_socket_path,
            "mtp": mtp_depth,
            "threads": threads,
            "ram_banks": ram_plan["ram_banks"] if ram_plan else None,
            "ram_read_workers": ram_plan["recommended_read_workers"] if ram_plan else None,
            "replica_group": str(intent.extra_options.get("replica_group") or "").strip() or None,
            "aimee_native_3slot": an_active,
        }
        return RenderedLaunchSpec(
            valid=len(issues) == 0,
            engine_id="smoothinfer",
            systemd_unit=f"smoothllm-deploy@{intent.deployment_id}.service",
            argv=tuple(argv),
            env=env,
            config_files={},
            health_url=f"http://127.0.0.1:{intent.listen_port}/health",
            effective_config=effective,
            aimee_native_bridge=bridge,
            issues=tuple(issues),
        )

    def prepare_artifact(
        self,
        req: ArtifactPrepRequest,
        progress: ProgressSink | None = None,
    ) -> ArtifactResult:
        if progress is not None:
            progress(1, 1, "Smoothinfer loads all 7 model formats natively; no conversion required.")
        key = hash_manifest(
            {
                "engine": "smoothinfer",
                "model_id": req.model.id,
                "local_path": req.model.local_path,
            }
        )
        return ArtifactResult(
            ready=bool(req.model.local_path),
            engine_id="smoothinfer",
            artifact_path=req.model.local_path,
            cache_key=key,
            disk_bytes=0,
            notes=("Smoothinfer natively loads GGUF, Safetensors, RAD, Basalt, Strata, ONNX, and PyTorch.",),
        )

    def probe_runtime(self, instance: RuntimeInstance) -> RuntimeTelemetry:
        ok, code, detail = probe_http_health(instance.health_url)
        an_ok: bool | None = None
        an_code: int | None = None
        if instance.aimee_native_health_url:
            an_ok, an_code, an_detail = probe_http_health(instance.aimee_native_health_url)
            detail = f"{detail}; aimee-native: {an_detail}"
        if ok and (an_ok is None or an_ok):
            readiness = "ready"
        elif ok and an_ok is False:
            readiness = "degraded"
        elif code is not None:
            readiness = "starting"
        else:
            readiness = "stopped"
        return RuntimeTelemetry(
            deployment_id=instance.deployment_id,
            engine_id="smoothinfer",
            reachable=ok,
            readiness=readiness,
            health_status_code=code,
            aimee_native_reachable=an_ok,
            aimee_native_status_code=an_code,
            detail=detail,
        )
