"""Host Wake-on-LAN (WoL) diagnostics, enablement, and idle auto-sleep management."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from smoothllm.system import collect_system_report

DEFAULT_POWER_CONFIG_PATH = Path("/etc/smoothllm/power.json")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _run_cmd(args: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    if not shutil.which(args[0]):
        return 127, "", f"{args[0]} not found"
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def parse_ethtool_wol(output: str) -> dict[str, Any]:
    """Parse `ethtool <iface>` output for Wake-on-LAN capabilities and current mode."""
    supports = ""
    current = ""
    for line in output.splitlines():
        s = line.strip()
        if s.startswith("Supports Wake-on:"):
            supports = s.split(":", 1)[1].strip()
        elif s.startswith("Wake-on:"):
            current = s.split(":", 1)[1].strip()
    return {
        "supports_wol": supports or None,
        "wol_mode": current or None,
        "supports_magic_packet": "g" in supports,
        "magic_packet_armed": "g" in current,
    }


def probe_wol_interfaces(root: Path = Path("/")) -> list[dict[str, Any]]:
    """Inspect physical network interfaces for MAC address, PCI wakeup, and WoL state."""
    net_dir = root / "sys/class/net"
    if not net_dir.is_dir():
        return []
    interfaces: list[dict[str, Any]] = []
    for iface_dir in sorted(net_dir.iterdir()):
        name = iface_dir.name
        if name == "lo":
            continue
        # Only physical devices have a `device` symlink under /sys/class/net/<if>/
        dev_dir = iface_dir / "device"
        if not dev_dir.exists():
            continue
        # Skip wireless interfaces (WoL magic packet is primarily wired Ethernet)
        if (iface_dir / "wireless").exists():
            continue

        mac = _read_text(iface_dir / "address") or ""
        operstate = _read_text(iface_dir / "operstate") or "unknown"
        carrier = _read_text(iface_dir / "carrier")
        pci_wakeup = _read_text(dev_dir / "power/wakeup")

        rc, out, _ = _run_cmd(["ethtool", name])
        ethtool_info = (
            parse_ethtool_wol(out)
            if rc == 0
            else {
                "supports_wol": None,
                "wol_mode": None,
                "supports_magic_packet": None,
                "magic_packet_armed": None,
            }
        )
        interfaces.append(
            {
                "interface": name,
                "mac": mac,
                "operstate": operstate,
                "carrier": carrier == "1" if carrier is not None else None,
                "pci_wakeup": pci_wakeup,
                **ethtool_info,
            }
        )
    return interfaces


def probe_nvidia_suspend_ready(root: Path = Path("/")) -> bool | None:
    """Check NVreg_PreserveVideoMemoryAllocations in /proc/driver/nvidia/params if present."""
    raw = _read_text(root / "proc/driver/nvidia/params")
    if not raw:
        return None
    for line in raw.splitlines():
        if line.startswith("PreserveVideoMemoryAllocations:"):
            val = line.split(":", 1)[1].strip()
            return val == "1"
    return False


def probe_sleep_capabilities(root: Path = Path("/")) -> dict[str, Any]:
    """Inspect kernel suspend states, NVIDIA VRAM preservation, and systemd sleep inhibitors."""
    states_raw = _read_text(root / "sys/power/state") or ""
    states = states_raw.split()

    mem_sleep_raw = _read_text(root / "sys/power/mem_sleep") or ""
    active_mem_sleep: str | None = None
    for tok in mem_sleep_raw.split():
        if tok.startswith("[") and tok.endswith("]"):
            active_mem_sleep = tok[1:-1]
            break

    rc, inh_out, _ = _run_cmd(["systemd-inhibit", "--list", "--no-legend", "--no-pager"])
    inhibitors: list[str] = []
    if rc == 0 and inh_out:
        for line in inh_out.splitlines():
            if "sleep" in line and "block" in line:
                inhibitors.append(line.strip())

    return {
        "supported_states": states,
        "suspend_supported": "mem" in states,
        "mem_sleep_mode": active_mem_sleep,
        "nvidia_preserve_vram": probe_nvidia_suspend_ready(root=root),
        "sleep_inhibitors": inhibitors,
    }


def probe_power_status(root: Path = Path("/")) -> dict[str, Any]:
    """Return full host Wake-on-LAN and suspend readiness diagnostics."""
    interfaces = probe_wol_interfaces(root=root)
    sleep_caps = probe_sleep_capabilities(root=root)
    wol_armed_ifaces = [
        i["interface"] for i in interfaces if i.get("magic_packet_armed") is True
    ]
    return {
        "schema_version": 1,
        "wol_ready": len(wol_armed_ifaces) > 0,
        "wol_armed_interfaces": wol_armed_ifaces,
        "interfaces": interfaces,
        "sleep": sleep_caps,
    }


def parse_proc_net_tcp_established(content: str, watched_ports: set[int]) -> dict[int, int]:
    """Count ESTABLISHED (state 01) TCP connections whose local port is in watched_ports."""
    counts: dict[int, int] = {}
    for line in content.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 4:
            continue
        local_addr = parts[1]
        state = parts[3]
        if state != "01" or ":" not in local_addr:
            continue
        port_hex = local_addr.rsplit(":", 1)[1]
        try:
            port = int(port_hex, 16)
        except ValueError:
            continue
        if port in watched_ports:
            counts[port] = counts.get(port, 0) + 1
    return counts


def count_active_tcp_connections(
    ports: list[int],
    root: Path = Path("/"),
) -> dict[int, int]:
    watched = set(ports)
    if not watched:
        return {}
    totals: dict[int, int] = {}
    for filename in ("proc/net/tcp", "proc/net/tcp6"):
        raw = _read_text(root / filename)
        if not raw:
            continue
        for port, count in parse_proc_net_tcp_established(raw, watched).items():
            totals[port] = totals.get(port, 0) + count
    return totals


def probe_gpu_busy_percent(root: Path = Path("/")) -> dict[str, int]:
    """Read AMD (`gpu_busy_percent`) and NVIDIA (`nvidia-smi`) GPU compute utilization."""
    busy: dict[str, int] = {}
    drm_dir = root / "sys/class/drm"
    if drm_dir.is_dir():
        for card in sorted(drm_dir.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            val = _read_text(card / "device/gpu_busy_percent")
            if val and val.isdigit():
                busy[card.name] = int(val)

    # Also query NVIDIA GPUs when nvidia-smi is installed and running on the live root
    if root == Path("/"):
        rc, out, _ = _run_cmd(
            ["nvidia-smi", "--query-gpu=index,utilization.gpu", "--format=csv,noheader,nounits"]
        )
        if rc == 0 and out:
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) == 2 and parts[1].isdigit():
                    busy[f"nvidia{parts[0]}"] = int(parts[1])
    return busy


@dataclass
class PowerConfig:
    idle_timeout_s: int = 900
    poll_interval_s: int = 30
    max_load_per_core: float = 0.20
    max_gpu_busy_percent: int = 5
    max_vram_used_ratio: float = 0.15
    ignore_vram_residency: bool = False
    watched_tcp_ports: list[int] = field(default_factory=lambda: [22, 8000, 8080, 11434])
    require_wol_armed: bool = True
    sleep_command: list[str] = field(default_factory=lambda: ["systemctl", "suspend"])

    @classmethod
    def from_file(cls, path: Path) -> "PowerConfig":
        if not path.is_file():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            idle_timeout_s=int(data.get("idle_timeout_s", cls.idle_timeout_s)),
            poll_interval_s=int(data.get("poll_interval_s", cls.poll_interval_s)),
            max_load_per_core=float(data.get("max_load_per_core", cls.max_load_per_core)),
            max_gpu_busy_percent=int(data.get("max_gpu_busy_percent", cls.max_gpu_busy_percent)),
            max_vram_used_ratio=float(data.get("max_vram_used_ratio", cls.max_vram_used_ratio)),
            ignore_vram_residency=bool(data.get("ignore_vram_residency", cls.ignore_vram_residency)),
            watched_tcp_ports=[int(p) for p in data.get("watched_tcp_ports", [22, 8000, 8080, 11434])],
            require_wol_armed=bool(data.get("require_wol_armed", cls.require_wol_armed)),
            sleep_command=list(data.get("sleep_command", ["systemctl", "suspend"])),
        )


def evaluate_sleep_eligibility(
    config: PowerConfig,
    report: dict[str, Any],
    power_status: dict[str, Any],
    root: Path = Path("/"),
) -> dict[str, Any]:
    """Determine whether the host is idle and safe to suspend."""
    blockers: list[str] = []

    if not power_status.get("sleep", {}).get("suspend_supported", False):
        blockers.append("kernel does not advertise 'mem' suspend support in /sys/power/state")

    if config.require_wol_armed and not power_status.get("wol_ready", False):
        blockers.append("Wake-on-LAN magic packet is not armed on any physical NIC")

    inhibitors = power_status.get("sleep", {}).get("sleep_inhibitors", [])
    if inhibitors:
        blockers.append(f"{len(inhibitors)} active systemd sleep inhibitor(s)")

    # CPU load check
    load_1m = report.get("load", {}).get("load_1m")
    cpus = max(1, int(report.get("cpu", {}).get("logical_cpus", 1)))
    if load_1m is not None and (load_1m / cpus) > config.max_load_per_core:
        blockers.append(f"CPU load {load_1m:.2f} exceeds idle threshold {config.max_load_per_core * cpus:.2f}")

    # GPU compute busy check
    for card, pct in probe_gpu_busy_percent(root=root).items():
        if pct > config.max_gpu_busy_percent:
            blockers.append(f"{card} compute busy {pct}% > {config.max_gpu_busy_percent}%")

    # Optional VRAM residency check (can be ignored if a resident llama-server keeps weights loaded while idle)
    if not config.ignore_vram_residency:
        for gpu in report.get("gpus", {}).get("drm_devices", []):
            total = gpu.get("vram_total_bytes")
            used = gpu.get("vram_used_bytes")
            if total and used is not None and total > 0:
                ratio = used / total
                if ratio > config.max_vram_used_ratio:
                    blockers.append(
                        f"{gpu.get('card', 'gpu')} VRAM usage {ratio * 100:.1f}% > "
                        f"{config.max_vram_used_ratio * 100:.1f}%"
                    )

    # Active TCP connections on inference / SSH ports
    active_conns = count_active_tcp_connections(config.watched_tcp_ports, root=root)
    if active_conns:
        desc = ", ".join(f"port {p} ({n})" for p, n in sorted(active_conns.items()))
        blockers.append(f"active TCP connections: {desc}")

    return {
        "eligible": len(blockers) == 0,
        "blockers": blockers,
        "active_connections": active_conns,
    }


class IdleSleepTracker:
    """Tracks continuous idle duration and decides when to trigger suspend."""

    def __init__(self, idle_timeout_s: int):
        self.idle_timeout_s = max(1, idle_timeout_s)
        self._idle_since: float | None = None

    def update(self, eligible: bool, now: float | None = None) -> tuple[bool, float]:
        ts = time.monotonic() if now is None else now
        if not eligible:
            self._idle_since = None
            return False, 0.0
        if self._idle_since is None:
            self._idle_since = ts
            return False, 0.0
        idle_s = ts - self._idle_since
        return idle_s >= self.idle_timeout_s, idle_s

    def reset(self) -> None:
        self._idle_since = None


def enable_wol(
    interface: str | None = None,
    dry_run: bool = False,
    root: Path = Path("/"),
) -> dict[str, Any]:
    """Arm Wake-on-LAN MagicPacket (`wol g`) and PCI wakeup on physical NIC(s)."""
    interfaces = probe_wol_interfaces(root=root)
    targets = [i["interface"] for i in interfaces if interface is None or i["interface"] == interface]
    if not targets:
        raise ValueError(
            f"No matching physical Ethernet interface found (requested={interface or 'all'})"
        )

    actions: list[dict[str, Any]] = []
    for iface in targets:
        cmd = ["ethtool", "-s", iface, "wol", "g"]
        wakeup_path = root / "sys/class/net" / iface / "device/power/wakeup"
        if dry_run:
            actions.append(
                {
                    "interface": iface,
                    "dry_run": True,
                    "command": cmd,
                    "wakeup_path": str(wakeup_path),
                }
            )
            continue

        rc, _, err = _run_cmd(cmd)
        if rc != 0:
            raise RuntimeError(f"ethtool failed on {iface}: {err}")
        wakeup_written = False
        if wakeup_path.exists():
            try:
                wakeup_path.write_text("enabled\n", encoding="utf-8")
                wakeup_written = True
            except OSError:
                wakeup_written = False
        actions.append(
            {
                "interface": iface,
                "dry_run": False,
                "wol_armed": True,
                "pci_wakeup_enabled": wakeup_written,
            }
        )

    return {"actions": actions}
