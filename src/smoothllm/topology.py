"""Read-only PCIe, NUMA, GPU locality, and NVMe storage topology probes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from smoothllm.ram_banks import DEFAULT_RAM_BANKS, plan_ram_banks, probe_l3_domains
from smoothllm.system import PCI_VENDOR_NAMES


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _parse_pcie_gts(raw: str | None) -> float | None:
    if not raw:
        return None
    parts = raw.split()
    try:
        return float(parts[0])
    except ValueError:
        return None


def _parse_int(raw: str | None) -> int | None:
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_active_scheduler(raw: str | None) -> str | None:
    if not raw:
        return None
    for token in raw.split():
        if token.startswith("[") and token.endswith("]"):
            return token[1:-1]
    return raw


def probe_topology(root: Path = Path("/")) -> dict[str, Any]:
    """Correlate NUMA nodes, GPU PCIe link health, and NVMe storage queues."""
    numa_map: dict[int, str] = {}
    node_dir = root / "sys/devices/system/node"
    if node_dir.is_dir():
        for entry in sorted(node_dir.glob("node[0-9]*")):
            idx = _parse_int(entry.name[len("node") :])
            if idx is not None:
                numa_map[idx] = _read_text(entry / "cpulist") or ""

    gpus: list[dict[str, Any]] = []
    drm_dir = root / "sys/class/drm"
    if drm_dir.is_dir():
        for card in sorted(drm_dir.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev_dir = card / "device"
            if not dev_dir.exists():
                continue
            resolved = dev_dir.resolve()
            pci_slot = resolved.name if ":" in resolved.name else None
            vendor_id = (_read_text(dev_dir / "vendor") or "unknown").lower()
            device_id = (_read_text(dev_dir / "device") or "unknown").lower()
            cur_speed = _read_text(dev_dir / "current_link_speed")
            max_speed = _read_text(dev_dir / "max_link_speed")
            cur_width = _parse_int(_read_text(dev_dir / "current_link_width"))
            max_width = _parse_int(_read_text(dev_dir / "max_link_width"))
            numa_node = _parse_int(_read_text(dev_dir / "numa_node"))
            local_cpulist = _read_text(dev_dir / "local_cpulist")
            if not local_cpulist and numa_node is not None and numa_node >= 0:
                local_cpulist = numa_map.get(numa_node)

            cur_gts = _parse_pcie_gts(cur_speed)
            max_gts = _parse_pcie_gts(max_speed)
            width_degraded = bool(
                cur_width is not None and max_width is not None and cur_width < max_width
            )
            speed_degraded = bool(
                cur_gts is not None and max_gts is not None and cur_gts < max_gts
            )

            # Walk upstream PCIe switch/root bridges (e.g. RDNA3 internal switch) so
            # a slot-level width or speed downgrade is not hidden by the endpoint link.
            upstream = resolved.parent
            for _ in range(4):
                if not (upstream / "current_link_width").is_file():
                    break
                up_cur_w = _parse_int(_read_text(upstream / "current_link_width"))
                up_max_w = _parse_int(_read_text(upstream / "max_link_width"))
                up_cur_s = _read_text(upstream / "current_link_speed")
                up_max_s = _read_text(upstream / "max_link_speed")
                up_cur_gts = _parse_pcie_gts(up_cur_s)
                up_max_gts = _parse_pcie_gts(up_max_s)
                if up_cur_w is not None and (cur_width is None or up_cur_w < cur_width):
                    cur_width = up_cur_w
                if up_cur_w is not None and up_max_w is not None and up_cur_w < up_max_w:
                    width_degraded = True
                if up_cur_gts is not None and (cur_gts is None or up_cur_gts < cur_gts):
                    cur_gts = up_cur_gts
                    cur_speed = up_cur_s
                if up_cur_gts is not None and up_max_gts is not None and up_cur_gts < up_max_gts:
                    speed_degraded = True
                upstream = upstream.parent

            gpus.append(
                {
                    "card": card.name,
                    "pci_slot": pci_slot,
                    "vendor": PCI_VENDOR_NAMES.get(vendor_id, vendor_id),
                    "vendor_id": vendor_id,
                    "device_id": device_id,
                    "numa_node": numa_node,
                    "local_cpulist": local_cpulist,
                    "current_link_speed": cur_speed,
                    "max_link_speed": max_speed,
                    "current_link_width": cur_width,
                    "max_link_width": max_width,
                    "pcie_width_degraded": width_degraded,
                    "pcie_speed_degraded": speed_degraded,
                }
            )

    nvme_devices: list[dict[str, Any]] = []
    block_dir = root / "sys/block"
    if block_dir.is_dir():
        for dev in sorted(block_dir.glob("nvme*")):
            model = _read_text(dev / "device/model")
            scheduler = _parse_active_scheduler(_read_text(dev / "queue/scheduler"))
            read_ahead_kb = _parse_int(_read_text(dev / "queue/read_ahead_kb"))
            numa_node = _parse_int(_read_text(dev / "device/numa_node"))
            nvme_devices.append(
                {
                    "device": dev.name,
                    "model": model,
                    "scheduler": scheduler,
                    "read_ahead_kb": read_ahead_kb,
                    "numa_node": numa_node,
                }
            )

    kfd_p2p_links = 0
    kfd_nodes_dir = root / "sys/class/kfd/kfd/topology/nodes"
    if kfd_nodes_dir.is_dir():
        for p2p_dir in kfd_nodes_dir.glob("*/p2p_links"):
            if p2p_dir.is_dir():
                kfd_p2p_links += sum(1 for _ in p2p_dir.iterdir())

    amd_gpu_count = sum(1 for g in gpus if g.get("vendor_id") == "0x1002")
    l3_domains = probe_l3_domains(root)
    ram_bank_plan = plan_ram_banks(0, ram_banks=DEFAULT_RAM_BANKS, root=root)

    return {
        "schema_version": 1,
        "numa_nodes": [{"node": idx, "cpulist": cpulist} for idx, cpulist in sorted(numa_map.items())],
        "l3_domains": l3_domains,
        "ram_banks": {
            "default_banks": ram_bank_plan["ram_banks"],
            "alignment_bytes": ram_bank_plan["alignment_bytes"],
            "recommended_read_workers": ram_bank_plan["recommended_read_workers"],
            "recommended_omp_proc_bind": ram_bank_plan["recommended_omp_proc_bind"],
            "recommended_omp_places": ram_bank_plan["recommended_omp_places"],
            "recommended_prefetch_bytes": ram_bank_plan["recommended_prefetch_bytes"],
            "evenly_divides_numa": ram_bank_plan["evenly_divides_numa"],
        },
        "gpus": gpus,
        "kfd_p2p_links": kfd_p2p_links,
        "multi_gpu_p2p_missing": amd_gpu_count >= 2 and kfd_p2p_links == 0,
        "nvme_devices": nvme_devices,
        "network": {
            "tcp_congestion_control": _read_text(root / "proc/sys/net/ipv4/tcp_congestion_control"),
            "default_qdisc": _read_text(root / "proc/sys/net/core/default_qdisc"),
            "busy_poll": _parse_int(_read_text(root / "proc/sys/net/core/busy_poll")),
            "busy_read": _parse_int(_read_text(root / "proc/sys/net/core/busy_read")),
        },
    }
