"""Versioned EngineAdapter registry for SmoothLLM (default: llama.cpp and smooth-radiance)."""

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
from smoothllm.adapters.llamacpp import LlamaCppAdapter, read_gguf_metadata
from smoothllm.adapters.radiance import RadianceAdapter, detect_legacy_radiance_setup
from smoothllm.adapters.strata import StrataAdapter


def create_default_registry(
    *,
    llamacpp: LlamaCppAdapter | None = None,
    radiance: RadianceAdapter | None = None,
    strata: StrataAdapter | None = None,
) -> EngineRegistry:
    """Create the default engine registry (llama.cpp and smooth-radiance; Strata opt-in only)."""
    adapters: list[EngineAdapter] = [
        llamacpp or LlamaCppAdapter(),
        radiance or RadianceAdapter(),
    ]
    if strata is not None:
        adapters.append(strata)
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
    "ProgressSink",
    "RenderedLaunchSpec",
    "ResourcePlan",
    "RuntimeInstance",
    "RuntimeTelemetry",
    "StrataAdapter",
    "ValidationIssue",
    "build_host_inventory_from_report",
    "build_host_inventory_from_snapshot",
    "create_default_registry",
    "detect_legacy_radiance_setup",
    "read_gguf_metadata",
]
