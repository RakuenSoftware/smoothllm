"""Strata EngineAdapter with geometry x backend dispatch and CMake invariant enforcement.

Implements ADR-0002, ADR-0003, and ADR-0007 for Strata (v0.2.33 / engine 0.1.83):
- Maps model architecture/geometry to exact binary (strata-engine, strata-q4-lite, strata-hy4,
  strata-inkling, strata-ling32) and backend build (cuda12, cuda13, hip-rx7900, hip-rx9070,
  hip-rx6000, hip-halo, sycl, hip-gfx906)
- Enforces upstream CMake guards:
  1. NVIDIA CUDA requires compute capability >= sm_80 (Ampere/Ada/Blackwell)
  2. STRATA_HIP_GFX906 (wave64) and STRATA_ENABLE_HIP (wave32) are mutually exclusive; rejects
     single-instance mixed gfx906 + gfx1100 plans
  3. SYCL is mutually exclusive with CUDA/HIP
- Automatically enables memory/disk prefix cache and emits serve-strata sidecar spec when
  aimee_native is enabled
"""

from __future__ import annotations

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
    AimeeNativePolicy,
    build_aimee_native_bridge_spec,
    match_aimee_native_model,
)
from smoothllm.ram_banks import resolve_ram_bank_env

DEFAULT_STRATA_LIB_DIR = Path("/usr/lib/smoothllm/strata")
DEFAULT_STRATA_CONTROL_BIN = Path("/usr/bin/strata-control")

# Per-model-geometry compiled binaries verified in M0-AUDIT.md §2.3
STRATA_GEOMETRIES: dict[str, dict[str, Any]] = {
    "flash_next": {
        "binary": "strata-engine",
        "pkg_slug": "flashnext",
        "architectures": ("flash_next", "qwen4", "qwen4exp", "qwen3_next", "qwen35", "gemma4"),
    },
    "q4_lite": {
        "binary": "strata-q4-lite",
        "pkg_slug": "q4lite",
        "architectures": ("q4_lite", "qwen4_q4", "qwen3_8", "qwen38"),
    },
    "hy4": {
        "binary": "strata-hy4",
        "pkg_slug": "hy4",
        "architectures": ("hy4", "hyv4", "hyv4flash"),
    },
    "inkling": {
        "binary": "strata-inkling",
        "pkg_slug": "inkling",
        "architectures": ("inkling",),
    },
    "ling32": {
        "binary": "strata-ling32",
        "pkg_slug": "ling32",
        "architectures": ("ling32", "bailing_hybrid"),
    },
}

STRATA_BACKENDS = (
    "cuda13",
    "cuda12",
    "hip-rx7900",
    "hip-rx9070",
    "hip-rx6000",
    "hip-halo",
    "hip-gfx906",
    "sycl",
)

VALID_STRATA_KV_DTYPES = ("f16", "bf16", "q8_0", "fp8", "i8")
SUPPORTED_STRATA_OPTIONS = (
    "max_tokens_per_seq",
    "max_num_seqs",
    "kv_cache_dtype",
    "listen_port",
    "backend",
    "geometry",
    "prefix_cache_dir",
    "prefix_cache_ram_mib",
    "expert_streaming",
    "ram_banks",
    "aimee_native",
)


def infer_strata_geometry(model: ModelRecord, explicit_geometry: str | None = None) -> str:
    if explicit_geometry and explicit_geometry in STRATA_GEOMETRIES:
        return explicit_geometry
    arch_hint = f"{model.architecture} {model.name} {model.id}".lower().replace("-", "_")
    for geom, spec in STRATA_GEOMETRIES.items():
        if any(token in arch_hint for token in spec["architectures"]):
            return geom
    return "flash_next"


def infer_strata_backend_for_device(device: HostDevice, explicit_backend: str | None = None) -> str | None:
    if explicit_backend:
        return explicit_backend
    if device.vendor == "nvidia":
        return "cuda13"
    if device.vendor == "amd":
        arch = (device.arch or "").lower()
        if arch.startswith("gfx110"):
            return "hip-rx7900"
        if arch.startswith("gfx120"):
            return "hip-rx9070"
        if arch.startswith("gfx103"):
            return "hip-rx6000"
        if arch.startswith("gfx115"):
            return "hip-halo"
        if arch == "gfx906":
            return "hip-gfx906"
        return "hip-rx7900"
    if device.vendor == "intel":
        return "sycl"
    return None


class StrataAdapter:
    engine_id: EngineId = "strata"
    adapter_api_version: int = ADAPTER_API_VERSION

    def __init__(
        self,
        *,
        lib_dir: Path = DEFAULT_STRATA_LIB_DIR,
        control_binary: Path = DEFAULT_STRATA_CONTROL_BIN,
    ) -> None:
        self.lib_dir = lib_dir
        self.control_binary = control_binary

    def _probe_version(self) -> str:
        if not self.control_binary.is_file():
            return ""
        try:
            proc = subprocess.run(
                [str(self.control_binary), "--version"],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            out = (proc.stdout or proc.stderr or "").strip()
            return out.splitlines()[0] if out else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def _binary_path(self, geometry: str, backend: str) -> Path:
        binary_name = STRATA_GEOMETRIES[geometry]["binary"]
        return self.lib_dir / backend / binary_name

    def probe_installation(self, host: HostInventory) -> InstallationReport:
        discovered_backends: list[str] = []
        plugins: dict[str, tuple[str, ...]] = {}
        if self.lib_dir.is_dir():
            for backend in STRATA_BACKENDS:
                bdir = self.lib_dir / backend
                if not bdir.is_dir():
                    continue
                found = tuple(
                    sorted(
                        geom
                        for geom, spec in STRATA_GEOMETRIES.items()
                        if (bdir / spec["binary"]).is_file()
                    )
                )
                if found:
                    discovered_backends.append(backend)
                    plugins[backend] = found

        installed = self.control_binary.is_file() or bool(discovered_backends)
        return InstallationReport(
            engine_id="strata",
            installed=installed,
            binary_path=str(self.control_binary),
            version=self._probe_version(),
            binary_sha256=hash_file_sha256(self.control_binary),
            backends=tuple(discovered_backends),
            plugins=plugins,
            plugin_manifest_hash=hash_manifest(plugins),
            details={"lib_dir": str(self.lib_dir), "geometries": list(STRATA_GEOMETRIES.keys())},
        )

    def describe_capabilities(
        self, install: InstallationReport, host: HostInventory
    ) -> CapabilityMatrix:
        entries: list[CapabilityEntry] = []
        highest: QualificationTier = "upstream_supported"

        for dev in host.devices:
            backend = infer_strata_backend_for_device(dev)
            if not backend:
                continue
            if dev.vendor == "nvidia" and dev.compute_capability and dev.compute_capability < (8, 0):
                entries.append(
                    CapabilityEntry(
                        engine_id="strata",
                        backend=backend,
                        device_arch=dev.arch or "unknown",
                        feature="cuda_min_sm80_rejected",
                        qualification_tier="upstream_supported",
                        notes="Strata CMake requires CUDA >= sm_80; older GPU rejected.",
                    )
                )
                continue
            geoms = install.plugins.get(backend, ())
            tier: QualificationTier = "package_built" if (install.installed and geoms) else "upstream_supported"
            if tier == "package_built" and highest == "upstream_supported":
                highest = "package_built"
            entries.append(
                CapabilityEntry(
                    engine_id="strata",
                    backend=backend,
                    device_arch=dev.arch or "unknown",
                    feature=f"geometries:{','.join(geoms) if geoms else 'none'}",
                    qualification_tier=tier,
                    notes=f"Mutually exclusive Strata {backend} binary matrix",
                )
            )

        entries.append(
            CapabilityEntry(
                engine_id="strata",
                backend="prefix-cache",
                device_arch="all",
                feature="aimee_native",
                qualification_tier="package_built" if host.aimee_native_installed else "upstream_supported",
                notes="PrefixCacheEngine + aimee-native serve-strata",
            )
        )

        return CapabilityMatrix(
            engine_id="strata",
            adapter_api_version=self.adapter_api_version,
            highest_tier=highest,
            entries=tuple(entries),
            supported_options=SUPPORTED_STRATA_OPTIONS,
            aimee_native_subcommand="serve-strata",
        )

    def inspect_model(
        self, model: ModelRecord, install: InstallationReport, host: HostInventory
    ) -> ModelCompatibility:
        meta = dict(model.metadata)
        meta.setdefault("architecture", model.architecture)
        geom = infer_strata_geometry(model)
        pkg_slug = STRATA_GEOMETRIES[geom]["pkg_slug"]

        aimee_match = match_aimee_native_model(
            meta,
            aimee_native_installed=host.aimee_native_installed,
            engine_id="strata",
        )

        req_pkgs: list[str] = []
        if not install.installed:
            req_pkgs.append("smoothllm-backend-strata")

        available_for_geom = [b for b, gs in install.plugins.items() if geom in gs]
        reasons: list[str] = []
        if not available_for_geom:
            default_backend = (
                infer_strata_backend_for_device(host.devices[0])
                if host.devices
                else "hip-rx7900"
            ) or "hip-rx7900"
            req_pkgs.append(f"smoothllm-backend-strata-{pkg_slug}-{default_backend}")
            reasons.append(
                f"Strata geometry {geom!r} binary ({STRATA_GEOMETRIES[geom]['binary']}) is not installed."
            )

        compatible = model.format in ("gguf", "strata", "safetensors", "")
        return ModelCompatibility(
            engine_id="strata",
            compatible=compatible,
            qualification_tier="package_built" if available_for_geom else "upstream_supported",
            requires_conversion=model.format not in ("gguf", "strata"),
            target_format="strata",
            aimee_native=aimee_match,
            reasons=tuple(reasons),
            required_packages=tuple(req_pkgs),
            extracted_metadata={**meta, "strata_geometry": geom},
        )

    def estimate_resources(
        self, intent: DeploymentIntent, model: ModelRecord, host: HostInventory
    ) -> ResourcePlan:
        meta = dict(model.metadata)
        meta.setdefault("architecture", model.architecture)
        aimee_match = match_aimee_native_model(
            meta,
            aimee_native_installed=host.aimee_native_installed,
            engine_id="strata",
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
        expert_streaming = bool(intent.extra_options.get("expert_streaming", False))
        # When expert streaming is explicitly enabled, cold experts stay in host RAM
        gpu_weight_share = int(weight_total * 0.55) if expert_streaming else weight_total
        host_expert_ram = weight_total - gpu_weight_share

        per_device: list[DeviceResourceBreakdown] = []
        for dev_id in intent.device_pool:
            dev_w = gpu_weight_share // n_devs
            per_device.append(
                DeviceResourceBreakdown(
                    device_id=dev_id,
                    weights_bytes=dev_w,
                    kv_cache_bytes=kv_total // n_devs,
                    scratch_comm_bytes=max(256 * 1024 * 1024, int(dev_w * 0.04)),
                    overhead_reserve_bytes=DEFAULT_OVERHEAD_RESERVE_BYTES,
                )
            )

        prefix_ram = 0
        staging_disk = 0
        notes: list[str] = [
            f"Strata geometry={infer_strata_geometry(model, intent.extra_options.get('geometry'))}."
        ]
        if aimee_policy.enabled and aimee_match.supported:
            prefix_ram = int(intent.extra_options.get("prefix_cache_ram_mib", 2048)) * 1024 * 1024
            staging_disk = max(2 * 1024**3, aimee_match.estimated_slot_snapshot_bytes * 4)
            notes.append(
                f"Aimee Native enabled ({aimee_match.adapter_id}): allocates "
                f"{prefix_ram // (1024 * 1024)} MiB RAM and {staging_disk // (1024 * 1024)} MiB disk for Strata prefix cache."
            )

        warnings: list[str] = []
        if confidence == "unknown":
            warnings.append("Model size or KV metadata is incomplete; verify VRAM before launch.")

        return ResourcePlan(
            engine_id="strata",
            per_device=tuple(per_device),
            host_ram_bytes=max(1024 * 1024 * 1024, host_expert_ram + prefix_ram + weight_total // 8),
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

        if intent.kv_cache_dtype.lower() not in VALID_STRATA_KV_DTYPES:
            issues.append(
                ValidationIssue(
                    code="unsupported_kv_dtype",
                    field="kv_cache_dtype",
                    message=f"Strata does not support kv_cache_dtype {intent.kv_cache_dtype!r}",
                    alternatives=VALID_STRATA_KV_DTYPES,
                )
            )

        unknown_opts = sorted(set(intent.extra_options.keys()) - set(SUPPORTED_STRATA_OPTIONS))
        for opt in unknown_opts:
            issues.append(
                ValidationIssue(
                    code="unsupported_option",
                    field=opt,
                    message=f"Unsupported Strata option {opt!r}; SmoothLLM never silently drops options.",
                    alternatives=SUPPORTED_STRATA_OPTIONS,
                )
            )

        geom = infer_strata_geometry(model, intent.extra_options.get("geometry"))
        if intent.extra_options.get("geometry") and intent.extra_options["geometry"] not in STRATA_GEOMETRIES:
            issues.append(
                ValidationIssue(
                    code="unsupported_geometry",
                    field="geometry",
                    message=f"Unknown Strata geometry {intent.extra_options['geometry']!r}",
                    alternatives=tuple(STRATA_GEOMETRIES.keys()),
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

        # Enforce upstream Strata CMake invariants (M0-AUDIT.md §2.3 & ADR-0002):
        # 1. No cross-vendor mixing (CUDA / HIP / SYCL are mutually exclusive)
        vendors = {d.vendor for d in pool_devs}
        if len(vendors) > 1:
            issues.append(
                ValidationIssue(
                    code="strata_mixed_vendor_forbidden",
                    field="device_pool",
                    message=f"Strata CUDA, HIP, and SYCL builds are mutually exclusive; cannot mix vendors {sorted(vendors)}.",
                    alternatives=("Use a single-vendor device pool or separate deployments per vendor",),
                )
            )

        # 2. NVIDIA requires compute capability >= sm_80
        for dev in pool_devs:
            if dev.vendor == "nvidia":
                cap = dev.compute_capability
                if cap is None and dev.arch and dev.arch.startswith("sm_"):
                    digits = dev.arch[3:]
                    if digits.isdigit() and len(digits) >= 2:
                        cap = (int(digits[:-1]), int(digits[-1]))
                if cap is not None and cap < (8, 0):
                    issues.append(
                        ValidationIssue(
                            code="strata_cuda_min_sm80",
                            field="device_pool",
                            message=(
                                f"Strata requires NVIDIA compute capability >= sm_80; "
                                f"device {dev.device_id} is sm_{cap[0]}{cap[1]}."
                            ),
                            alternatives=("Use llama.cpp CUDA/Vulkan for pre-Ampere GPUs",),
                        )
                    )

        # 3. Mutually exclusive AMD wave32 (STRATA_ENABLE_HIP) vs wave64 (STRATA_HIP_GFX906)
        amd_arches = {(d.arch or "").lower() for d in pool_devs if d.vendor == "amd"}
        if "gfx906" in amd_arches and any(a != "gfx906" for a in amd_arches):
            issues.append(
                ValidationIssue(
                    code="strata_mixed_wave32_wave64_forbidden",
                    field="device_pool",
                    message=(
                        "Strata forbids single-instance mixed gfx906 (STRATA_HIP_GFX906 wave64) and "
                        "RDNA wave32 (STRATA_ENABLE_HIP) plans; CMake enforces them as mutually exclusive builds."
                    ),
                    alternatives=(
                        "Use Radiance for mixed gfx1100 + gfx906 single-instance execution",
                        "Run separate Strata instances on homogeneous GPU pools",
                    ),
                )
            )

        selected_backend = (
            intent.backend
            or (infer_strata_backend_for_device(pool_devs[0]) if pool_devs else "hip-rx7900")
            or "hip-rx7900"
        )
        if selected_backend not in STRATA_BACKENDS:
            issues.append(
                ValidationIssue(
                    code="unsupported_backend",
                    field="backend",
                    message=f"Unknown Strata backend {selected_backend!r}",
                    alternatives=STRATA_BACKENDS,
                )
            )
        else:
            installed_geoms = install.plugins.get(selected_backend, ())
            if install.installed and geom not in installed_geoms:
                pkg = f"smoothllm-backend-strata-{STRATA_GEOMETRIES[geom]['pkg_slug']}-{selected_backend}"
                issues.append(
                    ValidationIssue(
                        code="strata_geometry_not_installed",
                        field="geometry",
                        message=(
                            f"Strata binary for geometry {geom!r} on backend {selected_backend!r} is not installed."
                        ),
                        alternatives=(f"apt install {pkg}",),
                    )
                )

        if intent.speculative_method:
            issues.append(
                ValidationIssue(
                    code="unsupported_speculative_method",
                    field="speculative_method",
                    message=f"Strata adapter does not support speculative_method {intent.speculative_method!r}",
                    alternatives=("Omit speculative_method or use llama.cpp / Radiance",),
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

        bin_path = self._binary_path(geom, selected_backend) if selected_backend in STRATA_BACKENDS else self.control_binary
        argv = [
            str(bin_path),
            "--model",
            model.local_path or f"/var/lib/smoothllm/models/{model.id}",
            "--host",
            "127.0.0.1",
            "--port",
            str(intent.listen_port),
            "--max-model-len",
            str(intent.max_tokens_per_seq),
            "--max-num-seqs",
            str(intent.max_num_seqs),
            "--kv-cache-dtype",
            intent.kv_cache_dtype.lower(),
        ]
        if intent.extra_options.get("expert_streaming"):
            argv.append("--expert-streaming")
        if "prefix_cache_ram_mib" in intent.extra_options:
            argv.extend(["--prefix-cache-ram-mib", str(int(intent.extra_options["prefix_cache_ram_mib"]))])

        env: dict[str, str] = {}
        ram_plan, ram_env, ram_err = resolve_ram_bank_env(
            intent.extra_options, total_bytes=plan.host_ram_bytes
        )
        if ram_err:
            issues.append(ValidationIssue(code="invalid_ram_banks", field="ram_banks", message=ram_err))
        else:
            env.update(ram_env)
        if selected_backend.startswith("hip-") and host.therock_root.is_dir():
            env["LD_LIBRARY_PATH"] = f"{host.therock_root}/lib:{host.therock_root}/lib64"
            env["ROCM_PATH"] = str(host.therock_root)
        bridge_spec: dict[str, Any] | None = None
        prefix_dir: str | None = None
        if (
            plan.aimee_native_policy.enabled
            and plan.aimee_native_match.supported
            and plan.aimee_native_match.adapter_id
        ):
            prefix_dir = str(
                intent.extra_options.get(
                    "prefix_cache_dir",
                    f"/var/lib/smoothllm/strata/prefix-cache/{intent.deployment_id}",
                )
            )
            argv.extend(["--prefix-cache", "--prefix-cache-dir", prefix_dir])
            env["STRATA_PROFILE"] = "aimee-native"
            bridge_spec = build_aimee_native_bridge_spec(
                deployment_id=intent.deployment_id,
                engine_id="strata",
                adapter_id=plan.aimee_native_match.adapter_id,
                upstream_port=intent.listen_port,
                policy=plan.aimee_native_policy,
                aimee_native_bin=host.aimee_native_binary,
            )

        effective = {
            "engine": "strata",
            "geometry": geom,
            "backend": selected_backend,
            "binary": str(bin_path),
            "per_slot_context": intent.max_tokens_per_seq,
            "max_num_seqs": intent.max_num_seqs,
            "kv_cache_dtype": intent.kv_cache_dtype.lower(),
            "device_pool": list(intent.device_pool),
            "prefix_cache_dir": prefix_dir,
            "aimee_native_enabled": bool(bridge_spec),
            "ram_banks": ram_plan["ram_banks"] if ram_plan else None,
        }

        return RenderedLaunchSpec(
            valid=len(issues) == 0,
            engine_id="strata",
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
        geom = infer_strata_geometry(req.model, req.options.get("geometry"))
        cache_key = hash_manifest(
            {
                "engine": "strata",
                "geometry": geom,
                "model_id": req.model.id,
                "local_path": req.model.local_path,
                "quantization": req.quantization,
                "target_arch": req.target_arch,
                "converter_version": req.converter_version,
            }
        )
        is_ready_fmt = req.model.format in ("gguf", "strata")
        if progress:
            progress(1, 1, f"Verified Strata {geom} artifact" if is_ready_fmt else f"Planned Strata {geom} pack")
        if is_ready_fmt:
            return ArtifactResult(
                ready=True,
                engine_id="strata",
                artifact_path=req.model.local_path,
                cache_key=cache_key,
                disk_bytes=req.model.size_bytes,
                converter_argv=(),
                notes=(f"Strata geometry {geom} consumes existing {req.model.format} artifact directly.",),
            )
        out_path = req.target_dir / f"{req.model.id}-{geom}.strata"
        conv_argv = (
            str(self.control_binary),
            "pack",
            "--geometry",
            geom,
            "--input",
            req.model.local_path,
            "--output",
            str(out_path),
        )
        return ArtifactResult(
            ready=not req.dry_run,
            engine_id="strata",
            artifact_path=str(out_path),
            cache_key=cache_key,
            disk_bytes=req.model.size_bytes,
            converter_argv=conv_argv,
            notes=(f"Planned Strata {geom} pack preparation.",),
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
            engine_id="strata",
            reachable=ok,
            readiness=readiness,
            health_status_code=code,
            aimee_native_reachable=an_ok,
            aimee_native_status_code=an_code,
            detail=detail,
        )
