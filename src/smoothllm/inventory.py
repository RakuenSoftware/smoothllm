"""Read-only Linux device inventory for managed inference discovery.

This reports observations, not engine compatibility or qualification. Missing
telemetry stays unknown and is not a resource budget.
"""

from __future__ import annotations

import csv
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypedDict

from smoothllm.system import parse_meminfo

_PCI_BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")
_NVIDIA_UUID = re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_VENDORS = {"0x1002": "amd", "0x10de": "nvidia", "0x8086": "intel"}
# Linux include/drm/intel/pciids.h (INTEL_RPLS_IDS). Platform labels,
# not compute targets or evidence of installed runtime support.
_INTEL_PLATFORMS = {"0xa780": "rpl-s"}


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _nonnegative(raw: str | None, base: int = 10) -> int | None:
    try:
        value = int(raw, base) if raw is not None else -1
    except ValueError:
        return None
    return value if value >= 0 else None


def _amd_architectures(root: Path) -> dict[str, str]:
    """Associate KFD GPU targets with PCI devices, never with node indices."""
    targets: dict[str, set[str]] = {}
    for node in (root / "sys/class/kfd/kfd/topology/nodes").glob("[0-9]*"):
        if not _nonnegative(_read_text(node / "gpu_id")):
            continue  # KFD also lists CPU nodes (gpu_id = 0).
        text = _read_text(node / "properties") or ""
        props = dict(line.split() for line in text.splitlines() if len(line.split()) == 2)
        domain = _nonnegative(props.get("domain"))
        location = _nonnegative(props.get("location_id"))
        target = _nonnegative(props.get("gfx_target_version"))
        if domain is None or domain > 0xFFFF or location is None or location > 0xFFFF or not target:
            continue
        major, remainder = divmod(target, 10000)
        minor, stepping = divmod(remainder, 100)
        if not major or minor > 0xF or stepping > 0xF:
            continue
        bdf = f"{domain:04x}:{location >> 8:02x}:{(location >> 3) & 0x1f:02x}.{location & 7}"
        targets.setdefault(bdf, set()).add(f"gfx{major}{minor:x}{stepping:x}")
    return {bdf: next(iter(arches)) for bdf, arches in targets.items() if len(arches) == 1}


@dataclass(frozen=True)
class DeviceObservation:
    device_id: str
    vendor: str
    pci_vendor_id: str | None
    pci_device_id: str | None
    arch: str | None
    numa_node: int | None
    total_vram_bytes: int | None
    used_vram_bytes: int | None
    free_vram_bytes: int | None
    uuid: str | None = None
    compute_capability: tuple[int, int] | None = None


class _NvidiaTelemetry(TypedDict, total=False):
    arch: str
    uuid: str
    compute_capability: tuple[int, int]
    total_vram_bytes: int
    used_vram_bytes: int | None
    free_vram_bytes: int | None


def _nvidia_telemetry() -> dict[str, _NvidiaTelemetry]:
    """Best-effort NVML observations from the system-packaged nvidia-smi."""
    try:
        result = subprocess.run(
            [
                "/usr/bin/nvidia-smi",
                "--query-gpu=pci.bus_id,uuid,compute_cap,memory.total,memory.used,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return {}

    observations: dict[str, _NvidiaTelemetry] = {}
    ambiguous: set[str] = set()
    for row in csv.reader(result.stdout.splitlines()):
        if len(row) != 6:
            continue
        raw_bdf, uuid, raw_cap, total_mib, used_mib, free_mib = (item.strip() for item in row)
        # NVML may render the domain as eight rather than four hex digits.
        bdf = re.sub(r"^0000(?=[0-9a-f]{4}:)", "", raw_bdf.lower())
        if not _PCI_BDF.fullmatch(bdf):
            continue
        if bdf in observations:
            ambiguous.add(bdf)
            continue
        cap = re.fullmatch(r"([1-9][0-9]?)\.([0-9])", raw_cap)
        fields: _NvidiaTelemetry = {}
        if cap:
            fields["arch"] = f"sm_{cap[1]}{cap[2]}"
            fields["compute_capability"] = (int(cap[1]), int(cap[2]))
        if _NVIDIA_UUID.fullmatch(uuid):
            fields["uuid"] = uuid
        total, used, free = (_nonnegative(value) for value in (total_mib, used_mib, free_mib))
        if total is not None:
            # NVML's counters can leave a gap for reserved memory. Do not infer free
            # bytes by subtracting used from total, or mix counters from two sources.
            fields["total_vram_bytes"] = total * 2**20
            fields["used_vram_bytes"] = used * 2**20 if used is not None and used <= total else None
            fields["free_vram_bytes"] = (
                free * 2**20
                if free is not None and free <= total and (used is None or used + free <= total)
                else None
            )
        observations[bdf] = fields
    return {bdf: fields for bdf, fields in observations.items() if bdf not in ambiguous}


@dataclass(frozen=True)
class InventorySnapshot:
    total_ram_bytes: int | None
    available_ram_bytes: int | None
    devices: tuple[DeviceObservation, ...]


def discover_inventory(root: Path = Path("/")) -> InventorySnapshot:
    """Discover PCI display/accelerator devices even without a DRM card node."""
    meminfo = parse_meminfo(_read_text(root / "proc/meminfo") or "")
    total_ram = meminfo.get("MemTotal")
    available_ram = meminfo.get("MemAvailable")
    architectures = _amd_architectures(root)
    devices: list[DeviceObservation] = []
    for dev in sorted((root / "sys/bus/pci/devices").glob("*")):
        bdf = dev.name
        if not _PCI_BDF.fullmatch(bdf):
            continue
        pci_class = _nonnegative(_read_text(dev / "class"), 16)
        if pci_class is None or pci_class >> 16 not in (0x03, 0x12):
            continue
        vendor_id = (_read_text(dev / "vendor") or "").lower() or None
        vendor = _VENDORS.get(vendor_id, "unknown") if vendor_id else "unknown"
        pci_device_id = (_read_text(dev / "device") or "").lower() or None
        arch = None
        total = used = None
        if vendor == "amd":
            arch = architectures.get(bdf)
            total = _nonnegative(_read_text(dev / "mem_info_vram_total"))
            used = _nonnegative(_read_text(dev / "mem_info_vram_used"))
        elif vendor == "intel" and pci_device_id:
            arch = _INTEL_PLATFORMS.get(pci_device_id)
        free = total - used if total is not None and used is not None and used <= total else None
        devices.append(DeviceObservation(
            device_id=bdf,
            vendor=vendor,
            pci_vendor_id=vendor_id,
            pci_device_id=pci_device_id,
            arch=arch,
            numa_node=_nonnegative(_read_text(dev / "numa_node")),
            total_vram_bytes=total,
            used_vram_bytes=used,
            free_vram_bytes=free,
        ))
    if root == Path("/") and any(device.vendor == "nvidia" for device in devices):
        telemetry = _nvidia_telemetry()
        devices = [
            replace(device, **telemetry.get(device.device_id, {})) if device.vendor == "nvidia" else device
            for device in devices
        ]
    return InventorySnapshot(
        total_ram_bytes=total_ram if total_ram is not None and total_ram > 0 else None,
        available_ram_bytes=(
            available_ram
            if total_ram is not None and available_ram is not None and 0 <= available_ram <= total_ram
            else None
        ),
        devices=tuple(devices),
    )
