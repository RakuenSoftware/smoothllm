"""Radiance EngineAdapter with multi-model adoption, heterogeneous AMD, and aimee-native hooks.

Implements ADR-0002, ADR-0006, and ADR-0007 for Radiance (2.10.1):
- Discovers radiance binary, arch/*.so plugins, and per-target kernel plugins (libr3d, libv20, etc.)
- Supports homogeneous gfx1100 and heterogeneous gfx1100 + gfx906 (TP=2 + EP=3) via isolated TheRock
- Never uses HSA_OVERRIDE_GFX_VERSION or modifies global ld.so.conf
- Automatically injects prefix-cache-mib + DeltaNet checkpoint settings and emits serve-radiance
  sidecar spec when aimee_native is enabled
- Provides non-destructive adoption/import of legacy /etc/smoothllm/radiance.yaml deployments
"""

from __future__ import annotations

import os
import shutil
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
from smoothllm.heterogeneous_amd import (
    AMD_ARCH_KERNEL_PLUGINS,
    plan_heterogeneous_amd,
    resolve_amd_kernel_plugin,
)
from smoothllm.ram_banks import resolve_ram_bank_env
from smoothllm.radiance import (
    DEFAULT_RADIANCE_BINARY,
    DEFAULT_RADIANCE_CONFIG_PATH,
    VALID_KV_CACHE_DTYPES,
    parse_radiance_yaml_all_models,
)

DEFAULT_RADIANCE_LIB_DIR = Path("/usr/lib/smoothllm/radiance")
DEFAULT_RADIANCE_ETC_DIR = Path("/etc/smoothllm/deployments")
DEFAULT_RADIANCE_NGRAM_DIR = Path("/run/radiance-ngram")
DEFAULT_RADIANCE_TUNE_DIR = Path("/var/lib/smoothllm/radiance/tune")
DEFAULT_RAD_CONVERT_CANDIDATES = (
    Path("/usr/bin/rad-convert"),
    Path("/opt/smooth-radiance/bin/rad-convert"),
    Path("/opt/radiance/bin/rad-convert"),
)
DEFAULT_RAD_TUNE_CANDIDATES = (
    Path("/usr/bin/rad-tune"),
    Path("/opt/smooth-radiance/bin/rad-tune"),
    Path("/opt/radiance/bin/rad-tune"),
)
DEFAULT_RADIANCE_HOME_CANDIDATES = (
    Path("/usr/share/smooth-radiance"),
    Path("/usr/share/radiance"),
    Path("/opt/smooth-radiance/share/radiance"),
)
MAX_AUTO_LOAD_WORKERS = 48


def resolve_rad_tune_binary(radiance_binary: Path = DEFAULT_RADIANCE_BINARY) -> Path:
    """Locate smooth-radiance's rad-tune kernel benchmark/tuning binary."""
    sibling = radiance_binary.with_name("rad-tune")
    if sibling.is_file():
        return sibling
    for cand in DEFAULT_RAD_TUNE_CANDIDATES:
        if cand.is_file():
            return cand
    return DEFAULT_RAD_TUNE_CANDIDATES[0]


def plan_rad_tune_command(
    *,
    arch: str,
    radiance_binary: Path = DEFAULT_RADIANCE_BINARY,
    tune_dir: Path = DEFAULT_RADIANCE_TUNE_DIR,
    therock_root: Path = Path("/opt/smoothllm/therock"),
    radiance_home: str | Path | None = None,
) -> dict[str, Any]:
    """Build a safe, unit-scoped rad-tune invocation to generate tune/<arch>.db."""
    norm_arch = arch.lower().strip()
    if not norm_arch or not all(ch.isalnum() or ch == "_" for ch in norm_arch):
        raise ValueError(f"invalid target architecture {arch!r}")
    tune_bin = resolve_rad_tune_binary(radiance_binary)
    out_db = tune_dir / f"{norm_arch}.db"
    env: dict[str, str] = {
        "GPU_MAX_ALLOC_PERCENT": "100",
        "GPU_MAX_HEAP_SIZE": "100",
        "MALLOC_ARENA_MAX": "2",
    }
    if radiance_home and Path(str(radiance_home)).is_dir():
        env["RADIANCE_HOME"] = str(radiance_home)
    else:
        for cand in DEFAULT_RADIANCE_HOME_CANDIDATES:
            if cand.is_dir():
                env["RADIANCE_HOME"] = str(cand)
                break
    if therock_root.is_dir():
        env["LD_LIBRARY_PATH"] = f"{therock_root}/lib:{therock_root}/lib64"
        env["ROCM_PATH"] = str(therock_root)
    return {
        "arch": norm_arch,
        "binary": str(tune_bin),
        "installed": tune_bin.is_file(),
        "output_db": str(out_db),
        "argv": [str(tune_bin), "--output", str(out_db)],
        "env": env,
    }


def resolve_rad_convert_binary(radiance_binary: Path) -> Path:
    """Locate smooth-radiance's real rad-convert binary."""
    sibling = radiance_binary.with_name("rad-convert")
    if sibling.is_file():
        return sibling
    for cand in DEFAULT_RAD_CONVERT_CANDIDATES:
        if cand.is_file():
            return cand
    return DEFAULT_RAD_CONVERT_CANDIDATES[0]


def resolve_rad_recipe(
    *,
    model: ModelRecord,
    quantization: str,
    explicit_recipe: str | None = None,
    radiance_home: str | Path | None = None,
) -> Path | None:
    """Resolve an explicit or shipped smooth-radiance .recipe file for non-native checkpoints."""
    if explicit_recipe:
        return Path(explicit_recipe)
    search_dirs: list[Path] = []
    if radiance_home:
        search_dirs.append(Path(radiance_home) / "recipes")
    for home in DEFAULT_RADIANCE_HOME_CANDIDATES:
        search_dirs.append(home / "recipes")
    tokens = [
        tok
        for tok in (model.id.lower(), model.architecture.lower(), quantization.lower())
        if tok
    ]
    for rdir in search_dirs:
        if not rdir.is_dir():
            continue
        for c in sorted(rdir.glob("*.recipe")):
            name = c.name.lower()
            if all(t in name for t in tokens[:2]):
                return c
    return None


def choose_radiance_load_workers(cpu_count: int | None = None) -> int:
    """Choose optimal parallel weight-rearrange workers for smooth-radiance (capped at 48)."""
    cpus = cpu_count if cpu_count is not None else (os.cpu_count() or 4)
    return min(MAX_AUTO_LOAD_WORKERS, max(2, cpus - 2))


def resolve_rad_tune_db(
    *,
    arch: str | None,
    explicit_path: str | None = None,
    radiance_home: str | Path | None = None,
    tune_dir: Path = DEFAULT_RADIANCE_TUNE_DIR,
) -> str | None:
    """Resolve an architecture-specific rad-tune kernel DB path when present on disk."""
    if explicit_path:
        return str(explicit_path)
    if not arch:
        return None
    norm = arch.lower().strip()
    candidates = [tune_dir / f"{norm}.db"]
    if radiance_home:
        candidates.append(Path(radiance_home) / "tune" / f"{norm}.db")
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None

SUPPORTED_NVIDIA_CUDA_ARCHES = (
    "sm_60",
    "sm_61",
    "sm_75",
    "sm_80",
    "sm_86",
    "sm_89",
    "sm_90",
    "sm_100",
    "sm_120",
    "sm_121",
)
PASCAL_CUDA_ARCHES = ("sm_60", "sm_61")


def _normalize_cuda_arch(dev: HostDevice) -> str:
    if dev.arch and dev.arch.lower().startswith("sm_"):
        return dev.arch.lower()
    if dev.compute_capability is not None:
        major, minor = dev.compute_capability
        return f"sm_{major}{minor}"
    return (dev.arch or "").lower()

SUPPORTED_RADIANCE_OPTIONS = (
    "max_tokens_per_seq",
    "max_num_seqs",
    "kv_cache_dtype",
    "listen_port",
    "backend",
    "tp",
    "ep",
    "prefix_cache_mib",
    "prefix_resume",
    "checkpoint_policy",
    "checkpoint_slots",
    "load_workers",
    "ngram_placement",
    "host_embeddings",
    "tune_db",
    "ram_banks",
    "replica_group",
    "num_speculative_tokens",
    "mtp_window",
    "draft_depth_load_from",
    "draft_depth_load_min",
    "aimee_native",
)


def detect_legacy_radiance_setup(
    *,
    config_path: Path = DEFAULT_RADIANCE_CONFIG_PATH,
    systemd_etc_dir: Path = Path("/etc/systemd/system"),
) -> dict[str, Any]:
    """Inspect existing unmanaged Radiance YAML, sibling models, custom drop-ins, and aimee-native unit."""
    if not config_path.is_file():
        return {
            "present": False,
            "config_path": str(config_path),
            "models": [],
            "has_sibling_models": False,
            "dropins": [],
            "legacy_aimee_native_unit": False,
            "requires_non_destructive_adoption": False,
        }
    raw = config_path.read_text(encoding="utf-8", errors="replace")
    parsed_all = parse_radiance_yaml_all_models(raw)
    models = parsed_all.get("models", {})
    dropin_dir = systemd_etc_dir / "radiance.service.d"
    dropins = sorted(p.name for p in dropin_dir.glob("*.conf")) if dropin_dir.is_dir() else []
    legacy_aimee = (systemd_etc_dir / "aimee-native-radiance.service").is_file()
    return {
        "present": True,
        "config_path": str(config_path),
        "server": parsed_all.get("server", {}),
        "models": list(models.keys()),
        "model_configs": models,
        "has_sibling_models": len(models) > 1,
        "dropins": dropins,
        "legacy_aimee_native_unit": legacy_aimee,
        "requires_non_destructive_adoption": True,
    }


class RadianceAdapter:
    engine_id: EngineId = "radiance"
    adapter_api_version: int = ADAPTER_API_VERSION

    def __init__(
        self,
        *,
        binary_path: Path = DEFAULT_RADIANCE_BINARY,
        lib_dir: Path = DEFAULT_RADIANCE_LIB_DIR,
        deployments_etc_dir: Path = DEFAULT_RADIANCE_ETC_DIR,
    ) -> None:
        self.binary_path = binary_path
        self.lib_dir = lib_dir
        self.deployments_etc_dir = deployments_etc_dir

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
        share_home = self.binary_path.parent.parent / "share/radiance"
        search_dirs = [self.lib_dir, share_home, self.binary_path.parent.parent / "lib"]
        arch_plugins: set[str] = set()
        kernel_plugins: set[str] = set()
        radiance_home: Path | None = None
        for base in search_dirs:
            if not base.is_dir():
                continue
            if radiance_home is None and (
                (base / "architectures").is_dir() or (base / "kernels").is_dir()
            ):
                radiance_home = base
            for arch_subdir in ("architectures", "arch"):
                arch_dir = base / arch_subdir
                if arch_dir.is_dir():
                    arch_plugins.update(p.name for p in arch_dir.glob("*.so"))
            kernels_dir = base / "kernels"
            if kernels_dir.is_dir():
                for p in kernels_dir.glob("lib*.so"):
                    kernel_plugins.add(p.name)
            for p in base.glob("lib*.so"):
                kernel_plugins.add(p.name)

        backends: list[str] = []
        if kernel_plugins & {"libr3d.so", "libr4d.so", "libr2d.so", "libhalo.so", "libcdna.so"}:
            backends.append("therock-hip" if host.therock_root.is_dir() else "rocm-hip")
        if "libv20.so" in kernel_plugins:
            backends.append("therock-gfx906" if host.therock_root.is_dir() else "v20-plugin-only")
        if "libcuda.so" in kernel_plugins:
            backends.append("cuda")
        if "libavx.so" in kernel_plugins or "libgeneric.so" in kernel_plugins or installed:
            backends.append("cpu-generic")

        plugins = {
            "arch": tuple(sorted(arch_plugins)),
            "kernels": tuple(sorted(kernel_plugins)),
        }
        return InstallationReport(
            engine_id="radiance",
            installed=installed,
            binary_path=str(self.binary_path),
            version=self._probe_version(),
            binary_sha256=hash_file_sha256(self.binary_path),
            backends=tuple(backends),
            plugins=plugins,
            plugin_manifest_hash=hash_manifest(plugins),
            details={
                "provider": "smooth-radiance",
                "lib_dir": str(self.lib_dir),
                "radiance_home": str(radiance_home or self.lib_dir),
                "therock_installed": host.therock_root.is_dir(),
                "cuda_plugin_installed": "libcuda.so" in kernel_plugins,
                "native_banks_supported": True,
                "load_workers_supported": True,
                "arch_plugin_count": len(arch_plugins),
                "kernel_plugin_count": len(kernel_plugins),
            },
        )

    def describe_capabilities(
        self, install: InstallationReport, host: HostInventory
    ) -> CapabilityMatrix:
        entries: list[CapabilityEntry] = []
        installed_kernels = set(install.plugins.get("kernels", ()))
        highest: QualificationTier = "upstream_supported"

        amd_arches: set[str] = set()
        for dev in host.devices:
            if dev.vendor != "amd":
                continue
            spec = resolve_amd_kernel_plugin(dev.arch)
            if not spec:
                continue
            amd_arches.add(str(dev.arch))
            plugin = str(spec["plugin"])
            has_plugin = plugin in installed_kernels
            if dev.arch == "gfx1100" and install.installed and has_plugin:
                tier: QualificationTier = "physically_qualified"
            elif dev.arch == "gfx906" and install.installed and has_plugin and host.therock_root.is_dir():
                tier = "software_verified"
            elif install.installed and has_plugin:
                tier = "package_built"
            else:
                tier = "upstream_supported"
            entries.append(
                CapabilityEntry(
                    engine_id="radiance",
                    backend="therock-hip" if (host.therock_root.is_dir() or dev.arch == "gfx906") else "rocm-hip",
                    device_arch=str(dev.arch),
                    feature=f"kernel_plugin:{plugin}",
                    qualification_tier=tier,
                    notes="Native AMD kernel plugin"
                    + (
                        " (default /opt/smoothllm/therock runtime)"
                        if host.therock_root.is_dir()
                        else (" (requires /opt/smoothllm/therock)" if dev.arch == "gfx906" else " (legacy /opt/rocm runtime)")
                    ),
                )
            )
            if tier == "physically_qualified":
                highest = "physically_qualified"
            elif tier == "software_verified" and highest != "physically_qualified":
                highest = "software_verified"
            elif tier == "package_built" and highest == "upstream_supported":
                highest = "package_built"

        if "gfx1100" in amd_arches and "gfx906" in amd_arches:
            entries.append(
                CapabilityEntry(
                    engine_id="radiance",
                    backend="therock-hip",
                    device_arch="gfx1100+gfx906",
                    feature="heterogeneous_tp2_ep3",
                    qualification_tier=(
                        "software_verified"
                        if (install.installed and host.therock_root.is_dir())
                        else "upstream_supported"
                    ),
                    notes="Decoupled TP (RDNA3) + EP (RDNA3 + MI50) pending bare-metal MI50 qualification",
                )
            )

        has_cuda_plugin = "libcuda.so" in installed_kernels
        for dev in host.devices:
            if dev.vendor != "nvidia":
                continue
            cuda_arch = _normalize_cuda_arch(dev)
            supported_sm = cuda_arch in SUPPORTED_NVIDIA_CUDA_ARCHES or (
                dev.compute_capability is not None and dev.compute_capability >= (6, 0)
            )
            if not supported_sm:
                continue
            if cuda_arch == "sm_120" and install.installed and has_cuda_plugin:
                tier = "software_verified"
            elif install.installed and has_cuda_plugin:
                tier = "package_built"
            else:
                tier = "upstream_supported"
            driver_note = (
                "requires legacy R580 proprietary driver + CUDA 12.9 runtime"
                if cuda_arch in PASCAL_CUDA_ARCHES
                else "uses nvidia-open driver + smooth-radiance-cuda"
            )
            entries.append(
                CapabilityEntry(
                    engine_id="radiance",
                    backend="cuda",
                    device_arch=cuda_arch or "nvidia",
                    feature="kernel_plugin:libcuda.so",
                    qualification_tier=tier,
                    notes=f"Native NVIDIA CUDA kernel plugin ({driver_note})",
                )
            )
            if tier == "software_verified" and highest != "physically_qualified":
                highest = "software_verified"
            elif tier == "package_built" and highest == "upstream_supported":
                highest = "package_built"

        entries.append(
            CapabilityEntry(
                engine_id="radiance",
                backend="native-banks",
                device_arch="amd",
                feature="aimee_native",
                qualification_tier=(
                    "physically_qualified"
                    if ("gfx1100" in amd_arches and host.aimee_native_installed and install.installed)
                    else ("package_built" if host.aimee_native_installed else "upstream_supported")
                ),
                notes="Native /v1/native/banks + /v1/native/tools via aimee-native serve-radiance",
            )
        )

        return CapabilityMatrix(
            engine_id="radiance",
            adapter_api_version=self.adapter_api_version,
            highest_tier=highest,
            entries=tuple(entries),
            supported_options=SUPPORTED_RADIANCE_OPTIONS,
            aimee_native_subcommand="serve-radiance",
        )

    def inspect_model(
        self, model: ModelRecord, install: InstallationReport, host: HostInventory
    ) -> ModelCompatibility:
        meta = dict(model.metadata)
        meta.setdefault("architecture", model.architecture)
        is_rad = model.format == "rad" or (
            bool(model.local_path) and model.local_path.lower().endswith(".rad")
        )
        is_gguf = model.format == "gguf" or (
            bool(model.local_path) and model.local_path.lower().endswith(".gguf")
        )
        is_native = is_rad or is_gguf
        reasons: list[str] = []
        if not is_native:
            reasons.append("Radiance loads native RAD and GGUF checkpoints directly; conversion is required for other formats.")

        aimee_match = match_aimee_native_model(
            meta,
            aimee_native_installed=host.aimee_native_installed,
            engine_id="radiance",
        )
        req_pkgs: list[str] = []
        installed_kernels = set(install.plugins.get("kernels", ()))
        has_nvidia = any(d.vendor == "nvidia" for d in host.devices)
        has_amd = any(d.vendor == "amd" for d in host.devices)

        if not install.installed:
            if has_nvidia and not has_amd:
                req_pkgs.append("smooth-radiance-cuda")
            else:
                req_pkgs.append("smooth-radiance")

        if has_nvidia and "libcuda.so" not in installed_kernels:
            if "smooth-radiance-cuda" not in req_pkgs:
                req_pkgs.append("smooth-radiance-cuda")

        for dev in host.devices:
            if dev.vendor == "amd":
                spec = resolve_amd_kernel_plugin(dev.arch)
                if spec and str(spec["plugin"]) not in installed_kernels:
                    suffix = str(spec["plugin"]).removeprefix("lib").removesuffix(".so")
                    pkg = f"smoothllm-backend-radiance-{suffix}"
                    if pkg not in req_pkgs:
                        req_pkgs.append(pkg)

        tier: QualificationTier = (
            "physically_qualified"
            if (aimee_match.adapter_id == "qwen4-35b-a3b" and install.installed)
            else ("package_built" if install.installed else "upstream_supported")
        )
        return ModelCompatibility(
            engine_id="radiance",
            compatible=True,
            qualification_tier=tier,
            requires_conversion=not is_native,
            target_format="gguf" if is_gguf else "rad",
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
            engine_id="radiance",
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

        dev_map = host.devices_by_id()
        pool_devs = [dev_map[d] for d in intent.device_pool if d in dev_map]
        num_experts = int(
            meta.get("num_local_experts") or meta.get("expert_count") or meta.get("num_experts") or 0
        )
        is_moe = num_experts > 1

        # Split trunk vs routed expert weight bytes for MoE models
        trunk_bytes = int(weight_total * 0.22) if is_moe else weight_total
        expert_bytes = weight_total - trunk_bytes if is_moe else 0

        # Recurrent/DeltaNet state + Aimee Native prefix cache & checkpoint slots
        recurrent_total = (
            int(meta.get("num_hidden_layers", 48)) * 4 * 1024 * 1024 * intent.max_num_seqs
            if aimee_match.is_hybrid_deltanet or meta.get("has_gated_deltanet") or meta.get("has_deltanet")
            else 0
        )
        prefix_cache_mib = 0
        checkpoint_bytes = 0
        if aimee_policy.enabled and aimee_match.supported:
            prefix_cache_mib = int(
                intent.extra_options.get("prefix_cache_mib", aimee_match.recommended_prefix_cache_mib)
            )
            if aimee_match.is_hybrid_deltanet:
                ckpt_slots = int(intent.extra_options.get("checkpoint_slots", aimee_match.checkpoint_slots))
                checkpoint_bytes = ckpt_slots * 8 * 1024 * 1024
        native_bank_bytes_total = prefix_cache_mib * 1024 * 1024 + checkpoint_bytes

        # Use heterogeneous planner if pool has AMD devices
        notes: list[str] = []
        warnings: list[str] = []
        per_device: list[DeviceResourceBreakdown] = []

        if pool_devs and all(d.vendor == "amd" for d in pool_devs):
            het = plan_heterogeneous_amd(
                devices=pool_devs,
                installed_kernel_plugins=set(),
                model_id=model.id,
                total_experts=num_experts,
                trunk_vram_bytes=trunk_bytes,
                kv_cache_bytes=kv_total + recurrent_total + native_bank_bytes_total,
                total_expert_weight_bytes=expert_bytes,
                quantization=intent.quantization or model.quantization,
                kv_cache_dtype=intent.kv_cache_dtype,
                therock_installed=host.therock_root.is_dir(),
            )
            n_tp = max(1, len(het.tp_ranks))
            for binding in het.rank_bindings:
                is_trunk = binding.role == "trunk_and_experts"
                dev_trunk = trunk_bytes // n_tp if is_trunk else 0
                dev_kv = kv_total // n_tp if is_trunk else 0
                dev_rec = recurrent_total // n_tp if is_trunk else 0
                dev_native = native_bank_bytes_total // n_tp if is_trunk else 0
                dev_experts = (
                    (expert_bytes * binding.assigned_experts) // max(1, num_experts)
                    if is_moe and num_experts > 0
                    else 0
                )
                per_device.append(
                    DeviceResourceBreakdown(
                        device_id=binding.device_id,
                        weights_bytes=dev_trunk,
                        resident_experts_bytes=dev_experts,
                        kv_cache_bytes=dev_kv,
                        recurrent_state_bytes=dev_rec,
                        native_bank_cache_bytes=dev_native,
                        scratch_comm_bytes=256 * 1024 * 1024,
                        overhead_reserve_bytes=DEFAULT_OVERHEAD_RESERVE_BYTES,
                    )
                )
            if het.is_heterogeneous:
                notes.append(
                    f"Heterogeneous AMD topology: TP={len(het.tp_ranks)} ({list(het.tp_ranks)}), "
                    f"EP={len(het.ep_ranks)} ({list(het.ep_ranks)}), tier={het.qualification_tier}."
                )
            warnings.extend(het.warnings)
        else:
            n_devs = max(1, len(intent.device_pool))
            for dev_id in intent.device_pool:
                per_device.append(
                    DeviceResourceBreakdown(
                        device_id=dev_id,
                        weights_bytes=trunk_bytes // n_devs,
                        resident_experts_bytes=expert_bytes // n_devs,
                        kv_cache_bytes=kv_total // n_devs,
                        recurrent_state_bytes=recurrent_total // n_devs,
                        native_bank_cache_bytes=native_bank_bytes_total // n_devs,
                        scratch_comm_bytes=256 * 1024 * 1024,
                        overhead_reserve_bytes=DEFAULT_OVERHEAD_RESERVE_BYTES,
                    )
                )

        if aimee_policy.enabled and aimee_match.supported:
            notes.append(
                f"Aimee Native enabled ({aimee_match.adapter_id}): prefix-cache-mib={prefix_cache_mib}"
                + (
                    f", checkpoint-policy=tip-only, checkpoint-slots={aimee_match.checkpoint_slots}."
                    if aimee_match.is_hybrid_deltanet
                    else "."
                )
            )
        if confidence == "unknown":
            warnings.append("Model size or architecture KV metadata is incomplete; verify VRAM before launch.")

        ple_ram = int(weight_total * 0.12) if meta.get("has_ple") or aimee_match.adapter_id == "qwen4-35b-a3b" else 0
        host_ram = max(1024 * 1024 * 1024, ple_ram + weight_total // 10)
        staging_disk = 0 if model.format == "rad" else int(weight_total * 1.15)

        return ResourcePlan(
            engine_id="radiance",
            per_device=tuple(per_device),
            host_ram_bytes=host_ram,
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

        if intent.kv_cache_dtype.lower() not in VALID_KV_CACHE_DTYPES:
            issues.append(
                ValidationIssue(
                    code="unsupported_kv_dtype",
                    field="kv_cache_dtype",
                    message=f"Radiance does not support kv_cache_dtype {intent.kv_cache_dtype!r}",
                    alternatives=VALID_KV_CACHE_DTYPES,
                )
            )

        unknown_opts = sorted(set(intent.extra_options.keys()) - set(SUPPORTED_RADIANCE_OPTIONS))
        for opt in unknown_opts:
            issues.append(
                ValidationIssue(
                    code="unsupported_option",
                    field=opt,
                    message=f"Unsupported Radiance option {opt!r}; SmoothLLM never silently drops options.",
                    alternatives=SUPPORTED_RADIANCE_OPTIONS,
                )
            )

        if not intent.device_pool:
            issues.append(
                ValidationIssue(
                    code="missing_device_pool",
                    field="device_pool",
                    message="Radiance requires at least one AMD or NVIDIA GPU PCI BDF in device_pool.",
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
                continue
            if dev.vendor not in ("amd", "nvidia"):
                issues.append(
                    ValidationIssue(
                        code="unsupported_vendor",
                        field="device_pool",
                        message=f"Radiance requires AMD or NVIDIA GPUs; {dev_id} is {dev.vendor!r}.",
                        alternatives=("Use llama.cpp for Intel devices",),
                    )
                )
                continue
            if dev.vendor == "nvidia" and dev.compute_capability is not None and dev.compute_capability < (6, 0):
                issues.append(
                    ValidationIssue(
                        code="radiance_cuda_min_sm60",
                        field="device_pool",
                        message=f"Radiance CUDA requires NVIDIA Pascal (sm_60) or newer; {dev_id} is sm_{dev.compute_capability[0]}{dev.compute_capability[1]}.",
                    )
                )
                continue
            pool_devs.append(dev)

        pool_vendors = {d.vendor for d in pool_devs}
        if len(pool_vendors) > 1:
            issues.append(
                ValidationIssue(
                    code="mixed_vendor_device_pool",
                    field="device_pool",
                    message="Radiance cannot span AMD and NVIDIA GPUs in a single deployment.",
                )
            )

        installed_kernels = set(install.plugins.get("kernels", ()))
        het = None
        if pool_devs and pool_vendors == {"amd"}:
            meta = dict(model.metadata)
            num_experts = int(
                meta.get("num_local_experts") or meta.get("expert_count") or meta.get("num_experts") or 0
            )
            trunk_bytes = sum(d.weights_bytes for d in plan.per_device)
            kv_bytes = sum(d.kv_cache_bytes for d in plan.per_device)
            expert_bytes = sum(d.resident_experts_bytes for d in plan.per_device)
            het = plan_heterogeneous_amd(
                devices=pool_devs,
                installed_kernel_plugins=installed_kernels,
                model_id=model.id,
                total_experts=num_experts,
                trunk_vram_bytes=trunk_bytes,
                kv_cache_bytes=kv_bytes,
                total_expert_weight_bytes=expert_bytes,
                quantization=intent.quantization or model.quantization,
                kv_cache_dtype=intent.kv_cache_dtype,
                therock_installed=host.therock_root.is_dir(),
            )
            for err in het.errors:
                issues.append(
                    ValidationIssue(
                        code="heterogeneous_amd_invalid",
                        field="device_pool",
                        message=err,
                    )
                )

        if intent.speculative_method and intent.speculative_method.lower() not in ("mtp", "ngram"):
            issues.append(
                ValidationIssue(
                    code="unsupported_speculative_method",
                    field="speculative_method",
                    message=f"Radiance does not support speculative_method {intent.speculative_method!r}",
                    alternatives=("mtp", "ngram"),
                )
            )

        if "prefix_resume" in intent.extra_options:
            pr = str(intent.extra_options["prefix_resume"])
            if pr not in ("nearest", "exact", "off"):
                issues.append(
                    ValidationIssue(
                        code="invalid_option_value",
                        field="prefix_resume",
                        message=f"Invalid Radiance prefix_resume {pr!r}",
                        alternatives=("nearest", "exact", "off"),
                    )
                )

        if "checkpoint_policy" in intent.extra_options:
            cp = str(intent.extra_options["checkpoint_policy"])
            if cp not in ("tip-only", "interval", "off"):
                issues.append(
                    ValidationIssue(
                        code="invalid_option_value",
                        field="checkpoint_policy",
                        message=f"Invalid Radiance checkpoint_policy {cp!r}",
                        alternatives=("tip-only", "interval", "off"),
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

        # Render structured YAML for this managed deployment under /etc/smoothllm/deployments/<id>/radiance.yaml
        tp_val = int(intent.extra_options.get("tp", len(het.tp_ranks) if het else max(1, len(intent.device_pool))))
        yaml_lines = [
            "server:",
            "  host: 127.0.0.1",
            f"  port: {intent.listen_port}",
            "models:",
            f"  {intent.alias}:",
            f"    model: {model.local_path or f'/var/lib/smoothllm/models/{model.id}.rad'}",
            f"    kv-cache-dtype: {intent.kv_cache_dtype.lower()}",
            f"    max-num-seqs: {intent.max_num_seqs}",
            f"    max-model-len: {intent.max_tokens_per_seq}",
            f"    tp: {tp_val}",
        ]
        if het and het.is_heterogeneous:
            ep_val = int(intent.extra_options.get("ep", len(het.ep_ranks)))
            yaml_lines.append(f"    ep: {ep_val}")
            yaml_lines.append(f"    devices: [{', '.join(intent.device_pool)}]")
        elif "ep" in intent.extra_options:
            yaml_lines.append(f"    ep: {int(intent.extra_options['ep'])}")

        injected_aimee: dict[str, Any] = {}
        bridge_spec: dict[str, Any] | None = None
        if (
            plan.aimee_native_policy.enabled
            and plan.aimee_native_match.supported
            and plan.aimee_native_match.adapter_id
        ):
            prefix_mib = int(
                intent.extra_options.get(
                    "prefix_cache_mib",
                    plan.aimee_native_match.recommended_prefix_cache_mib,
                )
            )
            yaml_lines.append(f"    prefix-cache-mib: {prefix_mib}")
            injected_aimee["prefix-cache-mib"] = prefix_mib
            if plan.aimee_native_match.is_hybrid_deltanet:
                ckpt_slots = int(
                    intent.extra_options.get("checkpoint_slots", plan.aimee_native_match.checkpoint_slots)
                )
                pr_val = str(intent.extra_options.get("prefix_resume", "nearest"))
                cp_val = str(intent.extra_options.get("checkpoint_policy", "tip-only"))
                yaml_lines.append(f"    prefix-resume: {pr_val}")
                yaml_lines.append(f"    checkpoint-policy: {cp_val}")
                yaml_lines.append(f"    checkpoint-slots: {ckpt_slots}")
                injected_aimee["prefix-resume"] = pr_val
                injected_aimee["checkpoint-policy"] = cp_val
                injected_aimee["checkpoint-slots"] = ckpt_slots

            bridge_spec = build_aimee_native_bridge_spec(
                deployment_id=intent.deployment_id,
                engine_id="radiance",
                adapter_id=plan.aimee_native_match.adapter_id,
                upstream_port=intent.listen_port,
                policy=plan.aimee_native_policy,
                aimee_native_bin=host.aimee_native_binary,
            )

        load_workers = (
            int(intent.extra_options["load_workers"])
            if "load_workers" in intent.extra_options
            else choose_radiance_load_workers()
        )
        yaml_lines.append(f"    load-workers: {load_workers}")

        # Single-slot MTP policy: run speculation only with 1 active slot; disable at >= 2 slots
        # while keeping drafter history synced (resumes immediately when concurrency drops to 1).
        if "num_speculative_tokens" in intent.extra_options:
            yaml_lines.append(f"    num-speculative-tokens: {int(intent.extra_options['num_speculative_tokens'])}")
        mtp_window: int | None = None
        if "mtp_window" in intent.extra_options:
            mtp_window = int(intent.extra_options["mtp_window"])
        elif intent.max_tokens_per_seq >= 65536:
            # Cap MTP drafter attention to O(1) at 64K-256K context lengths
            mtp_window = 8192
        if mtp_window is not None and mtp_window > 0:
            yaml_lines.append(f"    mtp-window: {mtp_window}")
        draft_load_from = int(intent.extra_options.get("draft_depth_load_from", 2))
        draft_load_min = int(intent.extra_options.get("draft_depth_load_min", 0))
        yaml_lines.append("    draft-window: fixed")
        yaml_lines.append("    draft-depth: fixed")
        yaml_lines.append("    draft-depth-load: on")
        yaml_lines.append(f"    draft-depth-load-from: {draft_load_from}")
        yaml_lines.append(f"    draft-depth-load-min: {draft_load_min}")

        ngram_placement: str | None = None
        if "ngram_placement" in intent.extra_options:
            ngram_placement = str(intent.extra_options["ngram_placement"])
        elif DEFAULT_RADIANCE_NGRAM_DIR.is_dir():
            ngram_placement = f"ram={DEFAULT_RADIANCE_NGRAM_DIR}"
        if ngram_placement:
            yaml_lines.append(f"    ngram-placement: {ngram_placement}")
        if "host_embeddings" in intent.extra_options:
            yaml_lines.append(f"    host-embeddings: {'true' if intent.extra_options['host_embeddings'] else 'false'}")
        if not bridge_spec:
            if "prefix_cache_mib" in intent.extra_options:
                yaml_lines.append(f"    prefix-cache-mib: {int(intent.extra_options['prefix_cache_mib'])}")
            if "prefix_resume" in intent.extra_options:
                yaml_lines.append(f"    prefix-resume: {intent.extra_options['prefix_resume']}")
            if "checkpoint_policy" in intent.extra_options:
                yaml_lines.append(f"    checkpoint-policy: {intent.extra_options['checkpoint_policy']}")
            if "checkpoint_slots" in intent.extra_options:
                yaml_lines.append(f"    checkpoint-slots: {int(intent.extra_options['checkpoint_slots'])}")

        rendered_yaml = "\n".join(yaml_lines) + "\n"
        cfg_path = self.deployments_etc_dir / intent.deployment_id / "radiance.yaml"

        env: dict[str, str] = {
            "GPU_MAX_ALLOC_PERCENT": "100",
            "GPU_MAX_HEAP_SIZE": "100",
            "RADIANCE_HC_WRITE_READ": "0",
            "MALLOC_ARENA_MAX": "2",
        }
        ram_plan, ram_env, ram_err = resolve_ram_bank_env(
            intent.extra_options, total_bytes=plan.host_ram_bytes
        )
        if ram_err:
            issues.append(ValidationIssue(code="invalid_ram_banks", field="ram_banks", message=ram_err))
        else:
            env.update(ram_env)
        radiance_home = install.details.get("radiance_home")
        if radiance_home and Path(str(radiance_home)).is_dir():
            env["RADIANCE_HOME"] = str(radiance_home)
        primary_arch = next((d.arch for d in pool_devs if d.arch), None)
        tune_db = resolve_rad_tune_db(
            arch=primary_arch,
            explicit_path=str(intent.extra_options["tune_db"]) if "tune_db" in intent.extra_options else None,
            radiance_home=radiance_home,
        )
        if tune_db:
            env["RADIANCE_TUNE_DB"] = tune_db
        uses_amd_pool = any(d.vendor == "amd" for d in pool_devs)
        if (het and het.requires_therock_runtime) or (uses_amd_pool and host.therock_root.is_dir()):
            # Unit-scoped default TheRock runtime path (ADR-0003 / ADR-0006); NEVER HSA_OVERRIDE_GFX_VERSION
            env["LD_LIBRARY_PATH"] = f"{host.therock_root}/lib:{host.therock_root}/lib64"
            env["ROCM_PATH"] = str(host.therock_root)

        argv = (
            str(self.binary_path),
            "--config",
            str(cfg_path),
        )
        source_is_gguf = model.format == "gguf" or model.local_path.lower().endswith(".gguf")
        effective = {
            "engine": "radiance",
            "alias": intent.alias,
            "per_slot_context": intent.max_tokens_per_seq,
            "max_num_seqs": intent.max_num_seqs,
            "kv_cache_dtype": intent.kv_cache_dtype.lower(),
            "device_pool": list(intent.device_pool),
            "heterogeneous_plan": het.to_dict() if het else None,
            "aimee_native_enabled": bool(bridge_spec),
            "aimee_native_injected_flags": injected_aimee,
            "load_workers": load_workers,
            "ngram_placement": ngram_placement,
            "tune_db": tune_db,
            "source_is_gguf": source_is_gguf,
            "ram_banks": ram_plan["ram_banks"] if ram_plan else None,
            "replica_group": str(intent.extra_options.get("replica_group") or "").strip() or None,
            "config_path": str(cfg_path),
        }

        return RenderedLaunchSpec(
            valid=len(issues) == 0,
            engine_id="radiance",
            systemd_unit=f"smoothllm-deploy@{intent.deployment_id}.service",
            argv=argv,
            env=env,
            config_files={"radiance.yaml": rendered_yaml},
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
        is_rad = req.model.format == "rad" or req.model.local_path.lower().endswith(".rad")
        is_gguf = req.model.format == "gguf" or req.model.local_path.lower().endswith(".gguf")
        is_native = is_rad or is_gguf
        cache_key = hash_manifest(
            {
                "engine": "radiance",
                "model_id": req.model.id,
                "local_path": req.model.local_path,
                "source_format": req.model.format or ("rad" if is_rad else ("gguf" if is_gguf else "unknown")),
                "quantization": req.quantization,
                "target_arch": req.target_arch,
                "converter_version": req.converter_version,
                "options": req.options,
            }
        )
        if is_native:
            fmt_label = "GGUF" if is_gguf else "RAD"
            if progress:
                progress(1, 1, f"Verified native {fmt_label} artifact")
            return ArtifactResult(
                ready=True,
                engine_id="radiance",
                artifact_path=req.model.local_path,
                cache_key=cache_key,
                disk_bytes=req.model.size_bytes,
                converter_argv=(),
                notes=(f"Native {fmt_label} artifact consumed directly by smooth-radiance without conversion.",),
            )
        rad_convert_bin = resolve_rad_convert_binary(self.binary_path)
        radiance_home = req.options.get("radiance_home")
        if not radiance_home:
            for cand in DEFAULT_RADIANCE_HOME_CANDIDATES:
                if cand.is_dir():
                    radiance_home = str(cand)
                    break
        recipe_path = resolve_rad_recipe(
            model=req.model,
            quantization=req.quantization,
            explicit_recipe=str(req.options["recipe"]) if req.options.get("recipe") else None,
            radiance_home=radiance_home,
        )
        kernel_plugin = resolve_amd_kernel_plugin(req.target_arch) if req.target_arch else None
        if progress:
            progress(1, 1, "Planned rad-convert checkpoint pack")
        out_path = req.target_dir / f"{req.model.id}-{req.quantization}-{req.target_arch}.rad"
        conv_argv = [str(rad_convert_bin)]
        if radiance_home:
            conv_argv.extend(["--home", str(radiance_home)])
        if kernel_plugin:
            conv_argv.extend(["--kernels", kernel_plugin])
        if recipe_path:
            conv_argv.extend(["--recipe", str(recipe_path)])
        if req.options.get("kv_cache_dtype"):
            conv_argv.extend(["--kv-cache-dtype", str(req.options["kv_cache_dtype"])])
        if req.options.get("reuse_rad"):
            conv_argv.extend(["--reuse", str(req.options["reuse_rad"])])
        if req.dry_run:
            conv_argv.append("--plan-only")
        conv_argv.extend([req.model.local_path, "-o", str(out_path)])
        notes = [
            f"Planned rad-convert ({rad_convert_bin.name}) for non-native checkpoint"
            f"{' using recipe ' + recipe_path.name if recipe_path else ''}."
        ]
        return ArtifactResult(
            ready=not req.dry_run,
            engine_id="radiance",
            artifact_path=str(out_path),
            cache_key=cache_key,
            disk_bytes=int(req.model.size_bytes * 1.15),
            converter_argv=tuple(conv_argv),
            notes=tuple(notes),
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
            engine_id="radiance",
            reachable=ok,
            readiness=readiness,
            health_status_code=code,
            aimee_native_reachable=an_ok,
            aimee_native_status_code=an_code,
            detail=detail,
        )
