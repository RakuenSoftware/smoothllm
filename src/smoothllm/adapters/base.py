"""Versioned EngineAdapter contract and shared dataclasses (ADR-0002).

Defines:
- Four-tier qualification model (upstream_supported, package_built, software_verified, physically_qualified)
- HostInventory keyed by stable PCI BDF / UUID (never transient GPU indices), preserving unknown telemetry as None
- Non-mutating estimate_resources() and validate_and_render() contracts
- EngineRegistry for llama.cpp and smooth-radiance
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Protocol
import urllib.error
import urllib.request

from smoothllm.aimee import AimeeNativeMatch, AimeeNativePolicy
from smoothllm.inventory import InventorySnapshot

ADAPTER_API_VERSION = 1

EngineId = Literal["llamacpp", "radiance", "smoothinfer"]
QualificationTier = Literal[
    "upstream_supported",
    "package_built",
    "software_verified",
    "physically_qualified",
]
EstimateConfidence = Literal["measured_metadata", "analytical", "unknown"]

QUALIFICATION_TIER_ORDER: dict[str, int] = {
    "upstream_supported": 1,
    "package_built": 2,
    "software_verified": 3,
    "physically_qualified": 4,
}

DEFAULT_OVERHEAD_RESERVE_BYTES = 1024 * 1024 * 1024  # 1 GiB/GPU baseline (ADR-0004/0006)


@dataclass(frozen=True)
class HostDevice:
    device_id: str  # Stable PCI BDF (e.g. "0000:c3:00.0") or UUID
    vendor: str  # "amd" | "nvidia" | "intel" | "cpu" | "unknown"
    arch: str | None  # e.g. "gfx1100", "gfx906", "sm_120", "rpl-s", or None when unknown
    name: str
    total_vram_bytes: int | None
    free_vram_bytes: int | None
    unmanaged_used_bytes: int | None = 0
    numa_node: int | None = None
    uuid: str | None = None
    compute_capability: tuple[int, int] | None = None  # For NVIDIA sm_XY checks
    pci_vendor_id: str | None = None
    pci_device_id: str | None = None

    @property
    def vram_telemetry_known(self) -> bool:
        return self.total_vram_bytes is not None and self.free_vram_bytes is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "vram_telemetry_known": self.vram_telemetry_known,
            "vendor": self.vendor,
            "arch": self.arch,
            "name": self.name,
            "total_vram_bytes": self.total_vram_bytes,
            "free_vram_bytes": self.free_vram_bytes,
            "unmanaged_used_bytes": self.unmanaged_used_bytes,
            "numa_node": self.numa_node,
            "uuid": self.uuid,
            "compute_capability": list(self.compute_capability) if self.compute_capability else None,
            "pci_vendor_id": self.pci_vendor_id,
            "pci_device_id": self.pci_device_id,
        }


@dataclass(frozen=True)
class HostInventory:
    devices: tuple[HostDevice, ...] = ()
    total_ram_bytes: int | None = None
    available_ram_bytes: int | None = None
    staging_free_disk_bytes: int | None = None
    runtime_tuple_id: str = ""
    runtime_tuple_hash: str = ""
    therock_root: Path = Path("/opt/smoothllm/therock")
    aimee_native_installed: bool = False
    aimee_native_binary: Path = Path("/usr/bin/aimee-native")

    def devices_by_id(self) -> dict[str, HostDevice]:
        return {d.device_id: d for d in self.devices}

    def to_dict(self) -> dict[str, Any]:
        return {
            "devices": [d.to_dict() for d in self.devices],
            "total_ram_bytes": self.total_ram_bytes,
            "available_ram_bytes": self.available_ram_bytes,
            "staging_free_disk_bytes": self.staging_free_disk_bytes,
            "runtime_tuple_id": self.runtime_tuple_id,
            "runtime_tuple_hash": self.runtime_tuple_hash,
            "therock_installed": self.therock_root.is_dir(),
            "aimee_native_installed": self.aimee_native_installed,
        }


@dataclass(frozen=True)
class InstallationReport:
    engine_id: EngineId
    installed: bool
    binary_path: str
    version: str
    binary_sha256: str
    backends: tuple[str, ...] = ()
    plugins: dict[str, tuple[str, ...]] = field(default_factory=dict)
    plugin_manifest_hash: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "installed": self.installed,
            "binary_path": self.binary_path,
            "version": self.version,
            "binary_sha256": self.binary_sha256,
            "backends": list(self.backends),
            "plugins": {k: list(v) for k, v in self.plugins.items()},
            "plugin_manifest_hash": self.plugin_manifest_hash,
            "details": self.details,
        }


@dataclass(frozen=True)
class CapabilityEntry:
    engine_id: EngineId
    backend: str
    device_arch: str
    feature: str
    qualification_tier: QualificationTier
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "backend": self.backend,
            "device_arch": self.device_arch,
            "feature": self.feature,
            "qualification_tier": self.qualification_tier,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class CapabilityMatrix:
    engine_id: EngineId
    adapter_api_version: int
    highest_tier: QualificationTier
    entries: tuple[CapabilityEntry, ...]
    supported_options: tuple[str, ...]
    aimee_native_subcommand: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "adapter_api_version": self.adapter_api_version,
            "highest_tier": self.highest_tier,
            "entries": [e.to_dict() for e in self.entries],
            "supported_options": list(self.supported_options),
            "aimee_native_subcommand": self.aimee_native_subcommand,
        }


@dataclass(frozen=True)
class ModelRecord:
    id: str
    name: str
    architecture: str = ""
    local_path: str = ""
    size_bytes: int = 0
    format: str = ""  # "gguf" | "rad" | "safetensors"
    quantization: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModelRecord:
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        return cls(
            id=str(data.get("id") or data.get("name") or "model"),
            name=str(data.get("name") or data.get("id") or "model"),
            architecture=str(data.get("architecture") or meta.get("architecture") or ""),
            local_path=str(data.get("local_path") or ""),
            size_bytes=int(data.get("size_bytes") or 0),
            format=str(data.get("format") or meta.get("format") or "").lower(),
            quantization=str(data.get("quantization") or meta.get("quantization") or ""),
            metadata=dict(meta),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "architecture": self.architecture,
            "local_path": self.local_path,
            "size_bytes": self.size_bytes,
            "format": self.format,
            "quantization": self.quantization,
            "metadata": self.metadata,
        }


@dataclass(frozen=True)
class ModelCompatibility:
    engine_id: EngineId
    compatible: bool
    qualification_tier: QualificationTier
    requires_conversion: bool
    target_format: str
    aimee_native: AimeeNativeMatch
    reasons: tuple[str, ...] = ()
    required_packages: tuple[str, ...] = ()
    extracted_metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "compatible": self.compatible,
            "qualification_tier": self.qualification_tier,
            "requires_conversion": self.requires_conversion,
            "target_format": self.target_format,
            "aimee_native": self.aimee_native.to_dict(),
            "reasons": list(self.reasons),
            "required_packages": list(self.required_packages),
            "extracted_metadata": self.extracted_metadata,
        }


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    field: str
    message: str
    alternatives: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "field": self.field,
            "message": self.message,
            "alternatives": list(self.alternatives),
        }


@dataclass(frozen=True)
class DeploymentIntent:
    deployment_id: str
    alias: str
    engine_id: EngineId
    model_id: str
    device_pool: tuple[str, ...]
    max_tokens_per_seq: int = 8192
    max_num_seqs: int = 1
    kv_cache_dtype: str = "q8_0"
    listen_port: int = 8000
    backend: str | None = None
    quantization: str | None = None
    speculative_method: str | None = None
    aimee_native: dict[str, Any] | None = None
    extra_options: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeploymentIntent:
        engine = str(data.get("engine") or data.get("engine_id") or "").lower()
        if engine not in ("llamacpp", "radiance", "smoothinfer"):
            raise ValueError(f"unsupported engine {engine!r}; expected llamacpp, radiance, or smoothinfer")
        raw_pool = data.get("device_pool") or []
        if not isinstance(raw_pool, list) or not all(isinstance(x, str) and x for x in raw_pool):
            raise ValueError("device_pool must be a list of stable device IDs (e.g. PCI BDFs)")
        max_tokens = int(data.get("max_tokens_per_seq") or 8192)
        max_seqs = int(data.get("max_num_seqs") or 1)
        listen_port = int(data.get("listen_port") or 8000)
        if max_tokens < 128:
            raise ValueError("max_tokens_per_seq must be >= 128")
        if max_seqs < 1:
            raise ValueError("max_num_seqs must be >= 1")
        if listen_port < 1024 or listen_port > 65535:
            raise ValueError("listen_port must be between 1024 and 65535")
        known_keys = {
            "deployment_id",
            "id",
            "alias",
            "engine",
            "engine_id",
            "model_id",
            "device_pool",
            "max_tokens_per_seq",
            "max_num_seqs",
            "kv_cache_dtype",
            "listen_port",
            "backend",
            "quantization",
            "speculative_method",
            "aimee_native",
            "extra_options",
            "dry_run",
            "priority",
            "startup_policy",
            "wake_policy",
            "mutex_group",
            "model",
        }
        extra = dict(data.get("extra_options") or {})
        for k, v in data.items():
            if k not in known_keys:
                extra[k] = v
        return cls(
            deployment_id=str(data.get("deployment_id") or data.get("id") or "dep-preview"),
            alias=str(data.get("alias") or data.get("model_id") or "deployment"),
            engine_id=engine,  # type: ignore[arg-type]
            model_id=str(data.get("model_id") or ""),
            device_pool=tuple(raw_pool),
            max_tokens_per_seq=max_tokens,
            max_num_seqs=max_seqs,
            kv_cache_dtype=str(data.get("kv_cache_dtype") or "q8_0"),
            listen_port=listen_port,
            backend=str(data["backend"]) if data.get("backend") else None,
            quantization=str(data["quantization"]) if data.get("quantization") else None,
            speculative_method=str(data["speculative_method"]) if data.get("speculative_method") else None,
            aimee_native=data.get("aimee_native") if isinstance(data.get("aimee_native"), dict) else None,
            extra_options=extra,
        )


@dataclass(frozen=True)
class DeviceResourceBreakdown:
    device_id: str
    weights_bytes: int = 0
    resident_experts_bytes: int = 0
    kv_cache_bytes: int = 0
    indexer_cache_bytes: int = 0
    recurrent_state_bytes: int = 0
    draft_mtp_bytes: int = 0
    native_bank_cache_bytes: int = 0
    scratch_comm_bytes: int = 0
    overhead_reserve_bytes: int = DEFAULT_OVERHEAD_RESERVE_BYTES

    @property
    def total_vram_bytes(self) -> int:
        return (
            self.weights_bytes
            + self.resident_experts_bytes
            + self.kv_cache_bytes
            + self.indexer_cache_bytes
            + self.recurrent_state_bytes
            + self.draft_mtp_bytes
            + self.native_bank_cache_bytes
            + self.scratch_comm_bytes
            + self.overhead_reserve_bytes
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "weights_bytes": self.weights_bytes,
            "resident_experts_bytes": self.resident_experts_bytes,
            "kv_cache_bytes": self.kv_cache_bytes,
            "indexer_cache_bytes": self.indexer_cache_bytes,
            "recurrent_state_bytes": self.recurrent_state_bytes,
            "draft_mtp_bytes": self.draft_mtp_bytes,
            "native_bank_cache_bytes": self.native_bank_cache_bytes,
            "scratch_comm_bytes": self.scratch_comm_bytes,
            "overhead_reserve_bytes": self.overhead_reserve_bytes,
            "total_vram_bytes": self.total_vram_bytes,
        }


@dataclass(frozen=True)
class ResourcePlan:
    engine_id: EngineId
    per_device: tuple[DeviceResourceBreakdown, ...]
    host_ram_bytes: int
    staging_disk_bytes: int
    estimate_confidence: EstimateConfidence
    aimee_native_match: AimeeNativeMatch
    aimee_native_policy: AimeeNativePolicy
    notes: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def total_vram_bytes(self) -> int:
        return sum(d.total_vram_bytes for d in self.per_device)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "per_device": [d.to_dict() for d in self.per_device],
            "total_vram_bytes": self.total_vram_bytes,
            "host_ram_bytes": self.host_ram_bytes,
            "staging_disk_bytes": self.staging_disk_bytes,
            "estimate_confidence": self.estimate_confidence,
            "aimee_native_match": self.aimee_native_match.to_dict(),
            "aimee_native_policy": self.aimee_native_policy.to_dict(),
            "notes": list(self.notes),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class RenderedLaunchSpec:
    valid: bool
    engine_id: EngineId
    systemd_unit: str
    argv: tuple[str, ...]
    env: dict[str, str]
    config_files: dict[str, str]
    health_url: str
    effective_config: dict[str, Any]
    aimee_native_bridge: dict[str, Any] | None
    issues: tuple[ValidationIssue, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "engine_id": self.engine_id,
            "systemd_unit": self.systemd_unit,
            "argv": list(self.argv),
            "env": dict(self.env),
            "config_files": dict(self.config_files),
            "health_url": self.health_url,
            "effective_config": self.effective_config,
            "aimee_native_bridge": self.aimee_native_bridge,
            "issues": [i.to_dict() for i in self.issues],
        }


ProgressSink = Callable[[int, int, str], None]


@dataclass(frozen=True)
class ArtifactPrepRequest:
    model: ModelRecord
    target_dir: Path
    quantization: str = "q8_0"
    target_arch: str = "gfx1100"
    converter_version: str = "1"
    options: dict[str, Any] = field(default_factory=dict)
    dry_run: bool = False


@dataclass(frozen=True)
class ArtifactResult:
    ready: bool
    engine_id: EngineId
    artifact_path: str
    cache_key: str
    disk_bytes: int
    converter_argv: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "engine_id": self.engine_id,
            "artifact_path": self.artifact_path,
            "cache_key": self.cache_key,
            "disk_bytes": self.disk_bytes,
            "converter_argv": list(self.converter_argv),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class RuntimeInstance:
    deployment_id: str
    systemd_unit: str
    health_url: str
    listen_port: int
    aimee_native_unit: str = ""
    aimee_native_health_url: str = ""


@dataclass(frozen=True)
class RuntimeTelemetry:
    deployment_id: str
    engine_id: EngineId
    reachable: bool
    readiness: str  # "ready" | "starting" | "degraded" | "stopped"
    health_status_code: int | None
    aimee_native_reachable: bool | None = None
    aimee_native_status_code: int | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "deployment_id": self.deployment_id,
            "engine_id": self.engine_id,
            "reachable": self.reachable,
            "readiness": self.readiness,
            "health_status_code": self.health_status_code,
            "aimee_native_reachable": self.aimee_native_reachable,
            "aimee_native_status_code": self.aimee_native_status_code,
            "detail": self.detail,
        }


def probe_http_health(url: str, *, timeout: float = 2.0) -> tuple[bool, int | None, str]:
    """Non-mutating local loopback HTTP readiness probe (ADR-0002 / ADR-0007)."""
    if not url:
        return False, None, "no health_url configured"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 200))
            return 200 <= code < 300, code, f"HTTP {code}"
    except urllib.error.HTTPError as exc:
        try:
            code = int(exc.code)
        finally:
            exc.close()
        return False, code, f"HTTP {code}"
    except OSError as exc:
        return False, None, str(exc)


class EngineAdapter(Protocol):
    engine_id: EngineId
    adapter_api_version: int

    def probe_installation(self, host: HostInventory) -> InstallationReport: ...

    def describe_capabilities(
        self, install: InstallationReport, host: HostInventory
    ) -> CapabilityMatrix: ...

    def inspect_model(
        self, model: ModelRecord, install: InstallationReport, host: HostInventory
    ) -> ModelCompatibility: ...

    def estimate_resources(
        self, intent: DeploymentIntent, model: ModelRecord, host: HostInventory
    ) -> ResourcePlan: ...

    def validate_and_render(
        self,
        intent: DeploymentIntent,
        model: ModelRecord,
        plan: ResourcePlan,
        install: InstallationReport,
        host: HostInventory,
    ) -> RenderedLaunchSpec: ...

    def prepare_artifact(
        self,
        req: ArtifactPrepRequest,
        progress: ProgressSink | None = None,
    ) -> ArtifactResult: ...

    def probe_runtime(self, instance: RuntimeInstance) -> RuntimeTelemetry: ...


def hash_file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_manifest(items: Any) -> str:
    payload = json.dumps(items, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def kv_bytes_per_element(kv_dtype: str) -> float:
    mapping = {
        "f32": 4.0,
        "fp32": 4.0,
        "f16": 2.0,
        "fp16": 2.0,
        "bf16": 2.0,
        "q8_0": 1.0625,
        "i8": 1.0,
        "fp8": 1.0,
        "i6r": 0.78125,
        "q4_0": 0.5625,
        "i4r": 0.5625,
        "nvfp4": 0.5625,
    }
    return mapping.get(kv_dtype.lower(), 1.0625)


def estimate_kv_cache_bytes(
    metadata: dict[str, Any],
    *,
    max_tokens_per_seq: int,
    max_num_seqs: int,
    kv_cache_dtype: str,
) -> tuple[int, EstimateConfidence]:
    """Compute exact KV cache bytes from model metadata when present, else flag unknown."""
    layers = metadata.get("num_hidden_layers") or metadata.get("block_count")
    kv_heads = metadata.get("num_key_value_heads") or metadata.get("attention.head_count_kv")
    head_dim = metadata.get("head_dim")
    if head_dim is None:
        hidden = metadata.get("hidden_size") or metadata.get("embedding_length")
        q_heads = metadata.get("num_attention_heads") or metadata.get("attention.head_count")
        if isinstance(hidden, int) and isinstance(q_heads, int) and q_heads > 0:
            head_dim = hidden // q_heads

    if (
        isinstance(layers, int)
        and isinstance(kv_heads, int)
        and isinstance(head_dim, int)
        and layers > 0
        and kv_heads > 0
        and head_dim > 0
    ):
        attn_layers = int(metadata.get("num_attention_layers") or layers)
        total_tokens = max_tokens_per_seq * max_num_seqs
        bpe = kv_bytes_per_element(kv_cache_dtype)
        kv_bytes = int(2 * attn_layers * kv_heads * head_dim * total_tokens * bpe)
        return kv_bytes, "measured_metadata"

    if isinstance(layers, int) and layers > 0:
        total_tokens = max_tokens_per_seq * max_num_seqs
        bpe = kv_bytes_per_element(kv_cache_dtype)
        return int(2 * layers * 8 * 128 * total_tokens * bpe), "analytical"

    return 0, "unknown"


class EngineRegistry:
    """Registry holding all accepted P0 SmoothLLM engine adapters."""

    def __init__(self, adapters: tuple[EngineAdapter, ...]) -> None:
        self._adapters: dict[EngineId, EngineAdapter] = {a.engine_id: a for a in adapters}

    def get(self, engine_id: str) -> EngineAdapter:
        if engine_id not in self._adapters:
            raise KeyError(
                f"unknown engine {engine_id!r}; accepted engines are {', '.join(sorted(self._adapters))}"
            )
        return self._adapters[engine_id]  # type: ignore[index]

    def all(self) -> tuple[EngineAdapter, ...]:
        return tuple(self._adapters.values())

    def engine_ids(self) -> tuple[str, ...]:
        return tuple(self._adapters.keys())


def build_host_inventory_from_snapshot(
    snapshot: InventorySnapshot,
    *,
    aimee_native_binary: Path = Path("/usr/bin/aimee-native"),
    therock_root: Path = Path("/opt/smoothllm/therock"),
    runtime_tuple_id: str = "",
    runtime_tuple_hash: str = "",
    staging_free_disk_bytes: int | None = None,
) -> HostInventory:
    """Translate read-only InventorySnapshot into HostInventory without fabricating missing telemetry."""
    devices: list[HostDevice] = []
    for obs in snapshot.devices:
        label = f"{obs.vendor}:{obs.arch}" if obs.arch else f"{obs.vendor}:{obs.device_id}"
        devices.append(
            HostDevice(
                device_id=obs.device_id,
                vendor=obs.vendor,
                arch=obs.arch,
                name=label,
                total_vram_bytes=obs.total_vram_bytes,
                free_vram_bytes=obs.free_vram_bytes,
                unmanaged_used_bytes=obs.used_vram_bytes,
                numa_node=obs.numa_node,
                uuid=obs.uuid,
                compute_capability=obs.compute_capability,
                pci_vendor_id=obs.pci_vendor_id,
                pci_device_id=obs.pci_device_id,
            )
        )
    return HostInventory(
        devices=tuple(devices),
        total_ram_bytes=snapshot.total_ram_bytes,
        available_ram_bytes=snapshot.available_ram_bytes,
        staging_free_disk_bytes=staging_free_disk_bytes,
        runtime_tuple_id=runtime_tuple_id,
        runtime_tuple_hash=runtime_tuple_hash,
        therock_root=therock_root,
        aimee_native_installed=aimee_native_binary.is_file(),
        aimee_native_binary=aimee_native_binary,
    )


def build_host_inventory_from_report(
    report: dict[str, Any],
    *,
    aimee_native_binary: Path = Path("/usr/bin/aimee-native"),
    therock_root: Path = Path("/opt/smoothllm/therock"),
    runtime_tuple_id: str = "",
    runtime_tuple_hash: str = "",
) -> HostInventory:
    """Translate collect_system_report() output into a stable-PCI-BDF HostInventory."""
    devices: list[HostDevice] = []
    raw_gpus = report.get("gpus")
    gpu_list = (
        raw_gpus.get("drm_devices", [])
        if isinstance(raw_gpus, dict)
        else (raw_gpus if isinstance(raw_gpus, list) else [])
    )
    for gpu in gpu_list:
        if not isinstance(gpu, dict):
            continue
        bdf = str(gpu.get("pci_slot") or gpu.get("card") or "unknown")
        vendor_raw = str(gpu.get("vendor") or "").lower()
        if "amd" in vendor_raw or "1002" in vendor_raw:
            vendor = "amd"
        elif "nvidia" in vendor_raw or "10de" in vendor_raw:
            vendor = "nvidia"
        elif "intel" in vendor_raw or "8086" in vendor_raw:
            vendor = "intel"
        else:
            vendor = vendor_raw or "unknown"
        arch_raw = gpu.get("gfx_target") or gpu.get("arch")
        arch = str(arch_raw) if arch_raw else None
        total_raw = gpu.get("vram_total_bytes")
        used_raw = gpu.get("vram_used_bytes")
        total_vram = int(total_raw) if isinstance(total_raw, int) and total_raw >= 0 else None
        used_vram = int(used_raw) if isinstance(used_raw, int) and used_raw >= 0 else None
        free_vram = (
            max(0, total_vram - used_vram)
            if total_vram is not None and used_vram is not None and used_vram <= total_vram
            else None
        )
        devices.append(
            HostDevice(
                device_id=bdf,
                vendor=vendor,
                arch=arch,
                name=str(gpu.get("name") or gpu.get("card") or bdf),
                total_vram_bytes=total_vram,
                free_vram_bytes=free_vram,
                unmanaged_used_bytes=used_vram,
                numa_node=gpu.get("numa_node") if isinstance(gpu.get("numa_node"), int) else None,
            )
        )
    mem = report.get("memory") if isinstance(report.get("memory"), dict) else {}
    total_ram_raw = mem.get("total_bytes")
    avail_ram_raw = mem.get("available_bytes")
    total_ram = int(total_ram_raw) if isinstance(total_ram_raw, int) and total_ram_raw > 0 else None
    avail_ram = int(avail_ram_raw) if isinstance(avail_ram_raw, int) and avail_ram_raw >= 0 else None
    return HostInventory(
        devices=tuple(devices),
        total_ram_bytes=total_ram,
        available_ram_bytes=avail_ram,
        runtime_tuple_id=runtime_tuple_id,
        runtime_tuple_hash=runtime_tuple_hash,
        therock_root=therock_root,
        aimee_native_installed=aimee_native_binary.is_file(),
        aimee_native_binary=aimee_native_binary,
    )
