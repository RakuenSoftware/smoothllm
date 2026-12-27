"""Versioned EngineAdapter registry for SmoothLLM (llama.cpp, smooth-radiance, and Smoothinfer)."""

from __future__ import annotations

from smoothllm.adapters.base import (
    ADAPTER_API_VERSION,
    ArtifactPrepRequest,
    ArtifactResult,
    CapabilityEntry,
    CapabilityMatrix,
    DeploymentIntent,
    DeviceResourceBreakdown,
    EngineAdapter,
    EngineId,
    EngineRegistry,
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
    build_host_inventory_from_report,
    build_host_inventory_from_snapshot,
)
from smoothllm.adapters.llamacpp import LlamaCppAdapter, choose_llamacpp_threads, read_gguf_metadata
from smoothllm.adapters.radiance import (
    RadianceAdapter,
    detect_legacy_radiance_setup,
    plan_rad_tune_command,
    resolve_rad_tune_binary,
)
from smoothllm.adapters.smoothinfer import (
    SmoothinferAdapter,
    normalize_smoothinfer_kv_dtype,
)


def create_default_registry(
    *,
    llamacpp: LlamaCppAdapter | None = None,
    radiance: RadianceAdapter | None = None,
    smoothinfer: SmoothinferAdapter | None = None,
) -> EngineRegistry:
    """Create the default engine registry (llama.cpp, smooth-radiance, and Smoothinfer)."""
    adapters: list[EngineAdapter] = [
        llamacpp or LlamaCppAdapter(),
        radiance or RadianceAdapter(),
        smoothinfer or SmoothinferAdapter(),
    ]
    return EngineRegistry(tuple(adapters))


__all__ = [
    "ADAPTER_API_VERSION",
    "ArtifactPrepRequest",
    "ArtifactResult",
    "CapabilityEntry",
    "CapabilityMatrix",
    "DeploymentIntent",
    "DeviceResourceBreakdown",
    "EngineAdapter",
    "EngineId",
    "EngineRegistry",
    "HostDevice",
    "HostInventory",
    "InstallationReport",
    "LlamaCppAdapter",
    "ModelCompatibility",
    "ModelRecord",
    "QualificationTier",
    "RadianceAdapter",
    "SmoothinferAdapter",
    "ProgressSink",
    "RenderedLaunchSpec",
    "ResourcePlan",
    "RuntimeInstance",
    "RuntimeTelemetry",
    "ValidationIssue",
    "build_host_inventory_from_report",
    "build_host_inventory_from_snapshot",
    "choose_llamacpp_threads",
    "create_default_registry",
    "detect_legacy_radiance_setup",
    "normalize_smoothinfer_kv_dtype",
    "plan_rad_tune_command",
    "read_gguf_metadata",
    "resolve_rad_tune_binary",
]
