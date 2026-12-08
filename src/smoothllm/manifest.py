"""Immutable versioned driver and compute-runtime manifest exporter (Milestone 0.2)."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import platform
from pathlib import Path
from typing import Any

from smoothllm import __version__
from smoothllm.apt_check import inspect_apt_config
from smoothllm.power import probe_power_status
from smoothllm.system import collect_system_report
from smoothllm.topology import probe_topology


def build_runtime_manifest(
    report: dict[str, Any] | None = None,
    topology: dict[str, Any] | None = None,
    apt_status: dict[str, Any] | None = None,
    power_status: dict[str, Any] | None = None,
    root: Path = Path("/"),
) -> dict[str, Any]:
    """Build an immutable driver/runtime manifest with a deterministic content SHA-256."""
    sys_report = collect_system_report(root=root) if report is None else report
    topo = probe_topology(root=root) if topology is None else topology
    apt = inspect_apt_config(root=root) if apt_status is None else apt_status
    pwr = probe_power_status(root=root) if power_status is None else power_status

    libc_name, libc_ver = platform.libc_ver()
    content: dict[str, Any] = {
        "schema_version": 1,
        "tool_version": __version__,
        "os": {
            **sys_report.get("os", {}),
            "libc": f"{libc_name} {libc_ver}".strip(),
        },
        "kernel": {
            "release": sys_report.get("kernel", {}).get("release"),
            "is_smoothkernel": sys_report.get("kernel", {}).get("is_smoothkernel"),
            "is_experimental_variant": sys_report.get("kernel", {}).get("is_experimental_variant"),
            "is_rc_kernel": sys_report.get("kernel", {}).get("is_rc_kernel"),
            "sched_bore_sysctl": sys_report.get("kernel", {}).get("sched_bore_sysctl"),
            "loaded_compute_modules": sys_report.get("kernel", {}).get("loaded_compute_modules", []),
            "config": sys_report.get("kernel", {}).get("config", {}),
        },
        "cpu": {
            "model_name": sys_report.get("cpu", {}).get("model_name"),
            "x86_64_hwcaps_level": sys_report.get("cpu", {}).get("x86_64_hwcaps_level"),
            "scaling_driver": sys_report.get("cpu", {}).get("scaling_driver"),
            "scaling_governor": sys_report.get("cpu", {}).get("scaling_governor"),
            "branch_sampling_capable": sys_report.get("cpu", {}).get("branch_sampling_capable"),
        },
        "gpus": sys_report.get("gpus", {}).get("drm_devices", []),
        "topology": {
            "numa_nodes": topo.get("numa_nodes", []),
            "nvme_devices": topo.get("nvme_devices", []),
            "network": topo.get("network", {}),
        },
        "runtimes": {
            "rocm_prefixes": sys_report.get("runtimes", {}).get("rocm_prefixes", []),
            "vulkan_devices": sys_report.get("runtimes", {}).get("vulkan_devices", []),
            "tuned_active": sys_report.get("runtimes", {}).get("tuned_active"),
            "tracked_packages": sys_report.get("runtimes", {}).get("tracked_packages", {}),
        },
        "apt": {
            "healthy": apt.get("healthy"),
            "pin_files": apt.get("pin_files", []),
            "sources": [s.get("file") for s in apt.get("sources", [])],
        },
        "power": {
            "wol_ready": pwr.get("wol_ready"),
            "wol_armed_interfaces": pwr.get("wol_armed_interfaces", []),
            "suspend_supported": pwr.get("sleep", {}).get("suspend_supported"),
        },
        "guardrails": sys_report.get("guardrails", {}),
    }

    canonical = json.dumps(content, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    return {
        "manifest_sha256": digest,
        "generated_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        **content,
    }
