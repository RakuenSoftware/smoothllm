"""Host Wake-on-LAN (WoL) diagnostics, enablement, and idle auto-sleep management."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from smoothllm.gpu_power import (
    DEFAULT_GPU_CAP_STATE_PATH,
    DEFAULT_GPU_OD_STATE_PATH,
    apply_amd_overdrive_caps,
    apply_gpu_power_caps,
    probe_gpu_power_caps,
    restore_gpu_power_caps,
)
from smoothllm.system import collect_system_report

DEFAULT_POWER_CONFIG_PATH = Path("/etc/smoothllm/power.json")
SLEEP_DAEMON_UNIT = "smoothllm-sleepd.service"
_SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9@._-]+$")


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
    watched_tcp_ports: list[int] = field(default_factory=lambda: [22, 8000, 8001, 8080, 11434])
    require_wol_armed: bool = True
    sleep_command: list[str] = field(default_factory=lambda: ["systemctl", "suspend"])
    stop_services_before_sleep: list[str] = field(default_factory=lambda: ["aimee-native-smoothinfer.service", "smoothinfer.service", "radiance.service"])
    pre_sleep_settle_s: float = 3.0
    post_resume_settle_s: float = 1.0
    drain_timeout_s: float = 15.0
    bridge_ready_timeout_s: float = 60.0
    pre_warm_paths: list[str] = field(default_factory=list)
    gpu_power_caps_w: dict[str, float] = field(default_factory=dict)
    gpu_od_caps: dict[str, dict[str, int]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "idle_timeout_s": self.idle_timeout_s,
            "poll_interval_s": self.poll_interval_s,
            "max_load_per_core": self.max_load_per_core,
            "max_gpu_busy_percent": self.max_gpu_busy_percent,
            "max_vram_used_ratio": self.max_vram_used_ratio,
            "ignore_vram_residency": self.ignore_vram_residency,
            "watched_tcp_ports": list(self.watched_tcp_ports),
            "require_wol_armed": self.require_wol_armed,
            "sleep_command": list(self.sleep_command),
            "stop_services_before_sleep": list(self.stop_services_before_sleep),
            "pre_sleep_settle_s": self.pre_sleep_settle_s,
            "post_resume_settle_s": self.post_resume_settle_s,
            "drain_timeout_s": self.drain_timeout_s,
            "bridge_ready_timeout_s": self.bridge_ready_timeout_s,
            "pre_warm_paths": list(self.pre_warm_paths),
            "gpu_power_caps_w": dict(self.gpu_power_caps_w),
            "gpu_od_caps": {k: dict(v) for k, v in self.gpu_od_caps.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], base: "PowerConfig | None" = None) -> "PowerConfig":
        ref = base or cls()
        raw_services = data.get("stop_services_before_sleep", ref.stop_services_before_sleep)
        if not isinstance(raw_services, list) or not all(isinstance(s, str) for s in raw_services):
            raise ValueError("stop_services_before_sleep must be a list of service names")
        raw_ports = data.get("watched_tcp_ports", ref.watched_tcp_ports)
        if not isinstance(raw_ports, list):
            raise ValueError("watched_tcp_ports must be a list of integers")
        raw_sleep_cmd = data.get("sleep_command", ref.sleep_command)
        if not isinstance(raw_sleep_cmd, list) or not raw_sleep_cmd or not all(
            isinstance(c, str) and c for c in raw_sleep_cmd
        ):
            raise ValueError("sleep_command must be a non-empty list of strings")
        raw_pre_warm = data.get("pre_warm_paths", ref.pre_warm_paths)
        if not isinstance(raw_pre_warm, list) or not all(isinstance(p, str) for p in raw_pre_warm):
            raise ValueError("pre_warm_paths must be a list of file or directory paths")
        raw_gpu_caps = data.get("gpu_power_caps_w", ref.gpu_power_caps_w)
        if not isinstance(raw_gpu_caps, dict):
            raise ValueError("gpu_power_caps_w must be a mapping of GPU selector to wattage")
        parsed_gpu_caps: dict[str, float] = {}
        for k, v in raw_gpu_caps.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError(f"invalid gpu_power_caps_w target: {k!r}")
            try:
                w = round(float(v), 2)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid gpu_power_caps_w wattage for {k!r}: {v!r}") from exc
            parsed_gpu_caps[k.strip().lower()] = w

        raw_gpu_od = data.get("gpu_od_caps", ref.gpu_od_caps)
        if not isinstance(raw_gpu_od, dict):
            raise ValueError("gpu_od_caps must be a mapping of GPU selector to OverDrive settings")
        parsed_gpu_od: dict[str, dict[str, int]] = {}
        for k, v in raw_gpu_od.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError(f"invalid gpu_od_caps target: {k!r}")
            if not isinstance(v, dict):
                raise ValueError(f"gpu_od_caps entry for {k!r} must be a mapping")
            entry: dict[str, int] = {}
            for field_name, field_val in v.items():
                if field_name not in {"max_sclk_mhz", "voltage_offset_mv"}:
                    raise ValueError(f"unknown gpu_od_caps field {field_name!r} for {k!r}")
                if isinstance(field_val, bool):
                    raise ValueError(f"invalid gpu_od_caps {field_name} for {k!r}: {field_val!r}")
                try:
                    entry[field_name] = int(field_val)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"invalid gpu_od_caps {field_name} for {k!r}: {field_val!r}") from exc
            parsed_gpu_od[k.strip().lower()] = entry

        cfg = cls(
            idle_timeout_s=int(data.get("idle_timeout_s", ref.idle_timeout_s)),
            poll_interval_s=int(data.get("poll_interval_s", ref.poll_interval_s)),
            max_load_per_core=float(data.get("max_load_per_core", ref.max_load_per_core)),
            max_gpu_busy_percent=int(data.get("max_gpu_busy_percent", ref.max_gpu_busy_percent)),
            max_vram_used_ratio=float(data.get("max_vram_used_ratio", ref.max_vram_used_ratio)),
            ignore_vram_residency=bool(data.get("ignore_vram_residency", ref.ignore_vram_residency)),
            watched_tcp_ports=[int(p) for p in raw_ports],
            require_wol_armed=bool(data.get("require_wol_armed", ref.require_wol_armed)),
            sleep_command=list(raw_sleep_cmd),
            stop_services_before_sleep=[s.strip() for s in raw_services if s.strip()],
            pre_sleep_settle_s=float(data.get("pre_sleep_settle_s", ref.pre_sleep_settle_s)),
            post_resume_settle_s=float(data.get("post_resume_settle_s", ref.post_resume_settle_s)),
            drain_timeout_s=float(data.get("drain_timeout_s", ref.drain_timeout_s)),
            bridge_ready_timeout_s=float(data.get("bridge_ready_timeout_s", ref.bridge_ready_timeout_s)),
            pre_warm_paths=[p.strip() for p in raw_pre_warm if p.strip()],
            gpu_power_caps_w=parsed_gpu_caps,
            gpu_od_caps=parsed_gpu_od,
        )
        validate_power_config(cfg)
        return cfg

    @classmethod
    def from_file(cls, path: Path) -> "PowerConfig":
        if not path.is_file():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(data)


def validate_power_config(config: PowerConfig) -> None:
    """Validate PowerConfig bounds and service names."""
    if config.idle_timeout_s < 1:
        raise ValueError("idle_timeout_s must be >= 1")
    if config.poll_interval_s < 1:
        raise ValueError("poll_interval_s must be >= 1")
    if config.max_load_per_core < 0.0:
        raise ValueError("max_load_per_core must be >= 0.0")
    if not (0 <= config.max_gpu_busy_percent <= 100):
        raise ValueError("max_gpu_busy_percent must be between 0 and 100")
    if not (0.0 <= config.max_vram_used_ratio <= 1.0):
        raise ValueError("max_vram_used_ratio must be between 0.0 and 1.0")
    for port in config.watched_tcp_ports:
        if not (1 <= port <= 65535):
            raise ValueError(f"invalid TCP port: {port}")
    for svc in config.stop_services_before_sleep:
        if not _SERVICE_NAME_RE.match(svc):
            raise ValueError(f"invalid systemd service name: {svc!r}")
    if not config.sleep_command or not all(isinstance(c, str) and c for c in config.sleep_command):
        raise ValueError("sleep_command must be a non-empty list of strings")
    if config.pre_sleep_settle_s < 0.0:
        raise ValueError("pre_sleep_settle_s must be >= 0.0")
    if config.post_resume_settle_s < 0.0:
        raise ValueError("post_resume_settle_s must be >= 0.0")
    if config.drain_timeout_s < 0.0:
        raise ValueError("drain_timeout_s must be >= 0.0")
    if config.bridge_ready_timeout_s < 0.0:
        raise ValueError("bridge_ready_timeout_s must be >= 0.0")
    for p in config.pre_warm_paths:
        if not isinstance(p, str) or not p.strip():
            raise ValueError(f"invalid pre_warm_paths entry: {p!r}")
    for target, watts in config.gpu_power_caps_w.items():
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"invalid gpu_power_caps_w target: {target!r}")
        if watts <= 0.0:
            raise ValueError(f"gpu_power_caps_w wattage for {target!r} must be > 0 (got {watts})")
    for target, od_spec in config.gpu_od_caps.items():
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"invalid gpu_od_caps target: {target!r}")
        if not isinstance(od_spec, dict) or not od_spec:
            raise ValueError(f"gpu_od_caps entry for {target!r} must specify max_sclk_mhz and/or voltage_offset_mv")
        for field_name, field_val in od_spec.items():
            if field_name == "max_sclk_mhz":
                if int(field_val) <= 0:
                    raise ValueError(f"gpu_od_caps max_sclk_mhz for {target!r} must be > 0 (got {field_val})")
            elif field_name == "voltage_offset_mv":
                if int(field_val) > 0:
                    raise ValueError(
                        f"gpu_od_caps voltage_offset_mv for {target!r} must be <= 0 (got {field_val})"
                    )
            else:
                raise ValueError(f"unknown gpu_od_caps field {field_name!r} for {target!r}")


def apply_persisted_gpu_settings(
    config: PowerConfig | None = None,
    *,
    config_path: Path = DEFAULT_POWER_CONFIG_PATH,
    root: Path = Path("/"),
) -> dict[str, Any]:
    """Re-apply persisted GPU power caps and AMD OverDrive settings from power.json."""
    cfg = config if config is not None else PowerConfig.from_file(config_path)
    gpu_power_caps_applied: dict[str, Any] | None = None
    gpu_od_caps_applied: dict[str, Any] | None = None

    if cfg.gpu_power_caps_w:
        try:
            gpu_power_caps_applied = apply_gpu_power_caps(
                cfg.gpu_power_caps_w,
                root=root,
                state_path=root / "run/smoothllm/gpu-power-cap-state.json",
            )
        except (ValueError, OSError) as exc:
            gpu_power_caps_applied = {"ok": False, "error": str(exc)}

    if cfg.gpu_od_caps:
        try:
            gpu_od_caps_applied = apply_amd_overdrive_caps(
                cfg.gpu_od_caps,
                root=root,
                state_path=root / "run/smoothllm/gpu-od-state.json",
            )
        except (ValueError, OSError) as exc:
            gpu_od_caps_applied = {"ok": False, "error": str(exc)}

    return {
        "gpu_power_caps_applied": gpu_power_caps_applied,
        "gpu_od_caps_applied": gpu_od_caps_applied,
    }


def save_power_config(
    config: PowerConfig,
    path: Path = DEFAULT_POWER_CONFIG_PATH,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate and atomically persist PowerConfig to disk."""
    validate_power_config(config)
    payload = config.to_dict()
    if dry_run:
        return {
            "dry_run": True,
            "path": str(path),
            "config": payload,
        }

    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".power-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return {
        "dry_run": False,
        "path": str(path),
        "config": payload,
    }


def inspect_sleep_daemon(unit: str = SLEEP_DAEMON_UNIT) -> dict[str, Any]:
    """Inspect enabled and active state of smoothllm-sleepd.service."""
    rc_en, out_en, err_en = _run_cmd(["systemctl", "is-enabled", unit])
    rc_ac, out_ac, err_ac = _run_cmd(["systemctl", "is-active", unit])
    enabled_state = out_en or err_en or ("unknown" if rc_en != 0 else "enabled")
    active_state = out_ac or err_ac or ("unknown" if rc_ac != 0 else "active")
    return {
        "unit": unit,
        "enabled": rc_en == 0 and enabled_state == "enabled",
        "active": rc_ac == 0 and active_state == "active",
        "enabled_state": enabled_state,
        "active_state": active_state,
    }


def set_sleep_daemon(
    enabled: bool,
    dry_run: bool = False,
    unit: str = SLEEP_DAEMON_UNIT,
) -> dict[str, Any]:
    """Enable or disable smoothllm-sleepd.service via systemctl."""
    cmd = ["systemctl", "enable", "--now", unit] if enabled else ["systemctl", "disable", "--now", unit]
    if dry_run:
        return {
            "unit": unit,
            "enabled": enabled,
            "dry_run": True,
            "command": cmd,
        }

    rc, out, err = _run_cmd(cmd, timeout=30.0)
    if rc != 0:
        raise RuntimeError(f"Failed to {'enable' if enabled else 'disable'} {unit}: {err or out}")
    return {
        "unit": unit,
        "enabled": enabled,
        "dry_run": False,
        "command": cmd,
        "status": inspect_sleep_daemon(unit=unit),
    }


AMD_DPM_POLICIES: dict[str, dict[str, Any]] = {
    "compute_auto": {"profile_index": "5", "profile_name": "COMPUTE", "dpm_level": "auto"},
    "layer_split_high": {"profile_index": "5", "profile_name": "COMPUTE", "dpm_level": "high"},
}


def parse_amd_active_power_profile(profile_text: str) -> str | None:
    """Parse the active profile index (marked with `*`) from sysfs pp_power_profile_mode."""
    for line in profile_text.splitlines():
        match = re.match(r"^\s*(\d+)\s+[A-Z0-9_]+\s*\*", line)
        if match:
            return match.group(1)
    return None


def read_amd_dpm_state(root: Path = Path("/")) -> dict[str, dict[str, str | None]]:
    """Read current DPM level and active power profile per AMD GPU card."""
    drm_dir = root / "sys/class/drm"
    if not drm_dir.is_dir():
        return {}
    state: dict[str, dict[str, str | None]] = {}
    for card in sorted(drm_dir.glob("card[0-9]*")):
        if "-" in card.name:
            continue
        dev_dir = card / "device"
        if _read_text(dev_dir / "vendor") != "0x1002":
            continue
        dpm_file = dev_dir / "power_dpm_force_performance_level"
        profile_file = dev_dir / "pp_power_profile_mode"
        if not dpm_file.exists():
            continue
        profile_text = _read_text(profile_file) or ""
        state[card.name] = {
            "dpm_level": _read_text(dpm_file),
            "active_profile": parse_amd_active_power_profile(profile_text),
        }
    return state


def restore_amd_dpm_state(
    saved_state: dict[str, dict[str, str | None]] | None = None,
    root: Path = Path("/"),
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Restore saved AMD GPU DPM level and power profile per card and verify readback."""
    state = saved_state
    if state is None and state_path is not None and state_path.is_file():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except (OSError, ValueError):
            state = None

    drm_dir = root / "sys/class/drm"
    restored: list[str] = []
    errors: dict[str, str] = {}
    if not state or not drm_dir.is_dir():
        return {"ok": True, "restored_cards": restored, "errors": errors}

    for card_name, card_state in sorted(state.items()):
        dev_dir = drm_dir / card_name / "device"
        dpm_file = dev_dir / "power_dpm_force_performance_level"
        profile_file = dev_dir / "pp_power_profile_mode"
        if not dpm_file.exists():
            continue
        target_dpm = card_state.get("dpm_level") or "auto"
        target_profile = card_state.get("active_profile")
        try:
            if target_profile is not None and profile_file.exists():
                dpm_file.write_text("manual\n", encoding="utf-8")
                profile_file.write_text(f"{target_profile}\n", encoding="utf-8")
            dpm_file.write_text(f"{target_dpm}\n", encoding="utf-8")
            readback = _read_text(dpm_file)
            if readback != target_dpm:
                errors[card_name] = f"readback mismatch: expected {target_dpm!r}, got {readback!r}"
                continue
            restored.append(card_name)
        except OSError as exc:
            errors[card_name] = str(exc)

    if not errors and state_path is not None:
        try:
            state_path.unlink(missing_ok=True)
        except OSError:
            pass
    return {"ok": len(errors) == 0, "restored_cards": restored, "errors": errors}


def apply_amd_dpm_policy(
    policy: str = "compute_auto",
    root: Path = Path("/"),
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Apply a named AMD GPU DPM/profile policy with state capture, readback, and rollback."""
    if policy not in AMD_DPM_POLICIES:
        raise ValueError(
            f"Unsupported AMD DPM policy: {policy!r} (expected one of {sorted(AMD_DPM_POLICIES)})"
        )
    spec = AMD_DPM_POLICIES[policy]
    saved_state = read_amd_dpm_state(root=root)
    if state_path is not None and saved_state:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(saved_state, indent=2) + "\n", encoding="utf-8")

    drm_dir = root / "sys/class/drm"
    applied: list[str] = []
    errors: dict[str, str] = {}
    target_dpm = str(spec["dpm_level"])
    profile_idx = str(spec["profile_index"])
    profile_name = str(spec["profile_name"])

    for card_name in sorted(saved_state):
        dev_dir = drm_dir / card_name / "device"
        dpm_file = dev_dir / "power_dpm_force_performance_level"
        profile_file = dev_dir / "pp_power_profile_mode"
        try:
            profile_text = _read_text(profile_file) or ""
            if re.search(rf"^\s*{re.escape(profile_idx)}\s+{re.escape(profile_name)}\b", profile_text, re.MULTILINE):
                dpm_file.write_text("manual\n", encoding="utf-8")
                profile_file.write_text(f"{profile_idx}\n", encoding="utf-8")
            dpm_file.write_text(f"{target_dpm}\n", encoding="utf-8")
            readback = _read_text(dpm_file)
            if readback != target_dpm:
                raise OSError(f"DPM readback mismatch: expected {target_dpm!r}, got {readback!r}")
            applied.append(card_name)
        except OSError as exc:
            errors[card_name] = str(exc)
            # Roll back already-modified cards so multi-GPU hosts never stay split-policy
            rollback_subset = {c: saved_state[c] for c in applied if c in saved_state}
            rollback_res = restore_amd_dpm_state(
                saved_state=rollback_subset,
                root=root,
                state_path=state_path,
            )
            return {
                "ok": False,
                "policy": policy,
                "applied_cards": [],
                "saved_state": saved_state,
                "errors": errors,
                "rolled_back": True,
                "rollback_result": rollback_res,
            }

    return {
        "ok": True,
        "policy": policy,
        "applied_cards": applied,
        "saved_state": saved_state,
        "errors": errors,
        "rolled_back": False,
    }


def apply_amd_dpm_compute(root: Path = Path("/")) -> list[str]:
    """Directly apply AMD COMPUTE power profile (5) with DPM=auto via sysfs (<10ms)."""
    res = apply_amd_dpm_policy(policy="compute_auto", root=root)
    return list(res["applied_cards"])


def pre_warm_page_cache(paths: list[str]) -> list[str]:
    """Issue non-blocking POSIX_FADV_WILLNEED hints to pull model files into RAM page cache."""
    if not paths or not hasattr(os, "posix_fadvise") or not hasattr(os, "POSIX_FADV_WILLNEED"):
        return []
    targets: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            targets.append(p)
        elif p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_file() and not child.name.startswith("."):
                    targets.append(child)
    warmed: list[str] = []
    for target in targets:
        try:
            fd = os.open(str(target), os.O_RDONLY)
        except OSError:
            continue
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_WILLNEED)
            warmed.append(str(target))
        except OSError:
            pass
        finally:
            os.close(fd)
    return warmed



DEFAULT_SLEEP_INHIBIT_REL = "run/smoothllm/sleep-inhibit.json"


def read_sleep_inhibit_state(root: Path = Path("/")) -> dict[str, Any] | None:
    """Read unified sleep inhibition state emitted by smoothllm-admin (ADR-0004)."""
    path = root / DEFAULT_SLEEP_INHIBIT_REL
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def order_services_for_pre_sleep_stop(services: list[str]) -> list[str]:
    """Ensure aimee-native bridges are always stopped BEFORE upstream inference engines (ADR-0004/0007)."""
    bridges: list[str] = []
    engines: list[str] = []
    seen: set[str] = set()
    for svc in services:
        if svc in seen:
            continue
        seen.add(svc)
        if svc.startswith("smoothllm-aimee-native@") or svc.startswith("aimee-native-"):
            bridges.append(svc)
        else:
            engines.append(svc)
    return [*bridges, *engines]


order_services_for_suspend = order_services_for_pre_sleep_stop


def _probe_http_ready(url: str, timeout: float = 1.5) -> bool:
    """Return True when an upstream loopback inference health probe returns HTTP 2xx."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= int(getattr(resp, "status", 200)) < 300
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError):
        return False


def wait_for_inference_drain(
    ports: list[int],
    *,
    timeout_s: float,
    root: Path = Path("/"),
    poll_interval_s: float = 0.25,
) -> dict[str, Any]:
    """Gracefully wait for active inference TCP connections to drain before suspend (ADR-0004)."""
    drain_ports = sorted({int(p) for p in ports if int(p) != 22})
    if not drain_ports or timeout_s <= 0.0:
        return {"drained": True, "elapsed_s": 0.0, "remaining_connections": {}}
    t0 = time.monotonic()
    deadline = t0 + timeout_s
    while True:
        active = count_active_tcp_connections(drain_ports, root=root)
        if not active:
            return {"drained": True, "elapsed_s": round(time.monotonic() - t0, 3), "remaining_connections": {}}
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return {
                "drained": False,
                "elapsed_s": round(time.monotonic() - t0, 3),
                "remaining_connections": active,
            }
        time.sleep(min(poll_interval_s, remaining))


def _is_aimee_bridge_unit(unit: str) -> bool:
    return unit.startswith("smoothllm-aimee-native@") or unit.startswith("aimee-native-")


def execute_suspend_with_hooks(
    config: PowerConfig,
    dry_run: bool = False,
    root: Path = Path("/"),
) -> dict[str, Any]:
    """Stop active GPU/inference services before suspend and restart them on wake."""
    inhibit_state = read_sleep_inhibit_state(root=root) or {}
    managed_stop = list(
        inhibit_state.get("stop_order_before_sleep")
        or inhibit_state.get("ordered_stop_units")
        or []
    )
    ordered_candidates = order_services_for_pre_sleep_stop(
        [*managed_stop, *config.stop_services_before_sleep]
    )
    active_services: list[str] = []
    for svc in ordered_candidates:
        rc, out, _ = _run_cmd(["systemctl", "is-active", svc], timeout=10.0)
        if rc == 0 and out.strip() == "active":
            active_services.append(svc)

    if dry_run:
        return {
            "dry_run": True,
            "active_services_to_stop": active_services,
            "sleep_command": list(config.sleep_command),
            "stopped_services": [],
            "restarted_services": [],
            "restart_errors": {},
        }

    stopped_services: list[str] = []
    restarted_services: list[str] = []
    restart_errors: dict[str, str] = {}
    bridge_readiness: dict[str, bool] = {}
    drain_info: dict[str, Any] = {"drained": True, "elapsed_s": 0.0, "remaining_connections": {}}
    tuned_reapplied: str | None = None
    amd_dpm_applied: list[str] = []
    gpu_power_caps_applied: dict[str, Any] | None = None
    gpu_od_caps_applied: dict[str, Any] | None = None
    pre_warmed_files: list[str] = []
    sleep_rc: int | None = None
    resume_timings_s: dict[str, float] = {}

    try:
        # Re-arm MagicPacket WoL on all physical Ethernet NICs immediately before
        # suspend (some drivers like r8169 reset Wake-on to 'd' across boot/resume).
        try:
            enable_wol()
        except (ValueError, RuntimeError, OSError):
            pass

        # Bounded graceful drain of active inference/bridge streams before stopping services (ADR-0004).
        if active_services and config.drain_timeout_s > 0:
            drain_ports = list(config.watched_tcp_ports)
            if isinstance(inhibit_state.get("watched_ports"), list):
                for p_val in inhibit_state["watched_ports"]:
                    try:
                        p_int = int(p_val)
                        if p_int not in drain_ports:
                            drain_ports.append(p_int)
                    except (TypeError, ValueError):
                        pass
            drain_info = wait_for_inference_drain(
                drain_ports,
                timeout_s=config.drain_timeout_s,
                root=root,
            )

        for svc in active_services:
            rc, out, err = _run_cmd(["systemctl", "stop", svc], timeout=60.0)
            if rc != 0:
                raise RuntimeError(f"Failed to stop {svc} before suspend: {err or out}")
            stopped_services.append(svc)

        # Allow amdgpu/KFD VM contexts to drain cleanly and flush journals/FS before S3.
        if stopped_services and config.pre_sleep_settle_s > 0:
            time.sleep(config.pre_sleep_settle_s)
        _run_cmd(["sync"], timeout=15.0)

        proc = subprocess.run(config.sleep_command, check=False)
        sleep_rc = proc.returncode
    finally:
        resume_t0 = time.monotonic()

        # 1. Fast critical path: apply AMD COMPUTE + DPM=auto directly via sysfs (<10ms)
        #    and kick off async kernel page-cache readahead before starting inference.
        t_step = time.monotonic()
        amd_dpm_applied = apply_amd_dpm_compute()
        resume_timings_s["amd_dpm_s"] = round(time.monotonic() - t_step, 3)

        if config.gpu_power_caps_w:
            t_step = time.monotonic()
            try:
                gpu_power_caps_applied = apply_gpu_power_caps(
                    config.gpu_power_caps_w,
                    root=root,
                    state_path=root / "run/smoothllm/gpu-power-cap-state.json",
                )
            except (ValueError, OSError) as exc:
                gpu_power_caps_applied = {"ok": False, "error": str(exc)}
            resume_timings_s["gpu_power_caps_s"] = round(time.monotonic() - t_step, 3)

        if config.gpu_od_caps:
            t_step = time.monotonic()
            try:
                gpu_od_caps_applied = apply_amd_overdrive_caps(
                    config.gpu_od_caps,
                    root=root,
                    state_path=root / "run/smoothllm/gpu-od-state.json",
                )
            except (ValueError, OSError) as exc:
                gpu_od_caps_applied = {"ok": False, "error": str(exc)}
            resume_timings_s["gpu_od_caps_s"] = round(time.monotonic() - t_step, 3)

        t_step = time.monotonic()
        if config.pre_warm_paths:
            pre_warmed_files = pre_warm_page_cache(config.pre_warm_paths)
        resume_timings_s["pre_warm_s"] = round(time.monotonic() - t_step, 3)

        # 2. Respect post_resume_settle_s measured from actual S3 resume timestamp
        #    so we never double-sleep after other resume work.
        t_step = time.monotonic()
        if stopped_services and config.post_resume_settle_s > 0:
            remaining_settle = config.post_resume_settle_s - (time.monotonic() - resume_t0)
            if remaining_settle > 0:
                time.sleep(remaining_settle)
        resume_timings_s["settle_s"] = round(time.monotonic() - t_step, 3)

        # 3. Start stopped services immediately (--no-block) so model loading begins
        #    without waiting for WoL re-arm or slow tuned-adm D-Bus reloads.
        #    Honor selective wake_policy (restore_order_on_wake) for managed deployments,
        #    starting upstream inference engines first and gating bound aimee-native bridges
        #    on upstream readiness probes when configured (ADR-0004 / ADR-0007).
        t_step = time.monotonic()
        managed_restore = inhibit_state.get("restore_order_on_wake")
        managed_stop_set = set(managed_stop)
        if isinstance(managed_restore, list) and managed_stop_set:
            restore_allowed = set(str(s) for s in managed_restore)
            to_restart = [
                svc for svc in reversed(stopped_services)
                if svc not in managed_stop_set or svc in restore_allowed
            ]
        else:
            to_restart = list(reversed(stopped_services))
        restore_deps = inhibit_state.get("restore_dependencies")
        if not isinstance(restore_deps, dict):
            restore_deps = {}
        engine_restarts = [svc for svc in to_restart if not _is_aimee_bridge_unit(svc)]
        bridge_restarts = [svc for svc in to_restart if _is_aimee_bridge_unit(svc)]
        for svc in engine_restarts:
            rc, out, err = _run_cmd(["systemctl", "start", "--no-block", svc], timeout=60.0)
            if rc == 0:
                restarted_services.append(svc)
            else:
                restart_errors[svc] = err or out or f"exit code {rc}"
        for svc in bridge_restarts:
            dep_info = restore_deps.get(svc)
            if isinstance(dep_info, dict) and dep_info.get("health_url") and config.bridge_ready_timeout_s > 0:
                health_url = str(dep_info["health_url"])
                deadline = time.monotonic() + config.bridge_ready_timeout_s
                ready = False
                while True:
                    if _probe_http_ready(health_url):
                        ready = True
                        break
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        break
                    time.sleep(min(0.25, rem))
                bridge_readiness[svc] = ready
                if not ready:
                    restart_errors[svc] = (
                        f"upstream engine health probe {health_url} did not become ready within "
                        f"{config.bridge_ready_timeout_s}s"
                    )
                    continue
            rc, out, err = _run_cmd(["systemctl", "start", "--no-block", svc], timeout=60.0)
            if rc == 0:
                restarted_services.append(svc)
            else:
                restart_errors[svc] = err or out or f"exit code {rc}"
        resume_timings_s["service_start_s"] = round(time.monotonic() - t_step, 3)

        # 4. Off-critical-path maintenance (runs concurrently with inference startup):
        #    re-arm WoL for the next sleep cycle and force full TuneD profile re-apply.
        t_step = time.monotonic()
        try:
            enable_wol()
        except (ValueError, RuntimeError, OSError):
            pass
        resume_timings_s["wol_rearm_s"] = round(time.monotonic() - t_step, 3)

        t_step = time.monotonic()
        rc_t, out_t, _ = _run_cmd(["tuned-adm", "active"], timeout=10.0)
        if rc_t == 0 and ":" in out_t:
            active_prof = out_t.split(":", 1)[1].strip()
            if active_prof:
                _run_cmd(["tuned-adm", "off"], timeout=15.0)
                rc_p, _, _ = _run_cmd(["tuned-adm", "profile", active_prof], timeout=30.0)
                if rc_p == 0:
                    tuned_reapplied = active_prof
        resume_timings_s["tuned_reapply_s"] = round(time.monotonic() - t_step, 3)
        resume_timings_s["total_post_resume_s"] = round(time.monotonic() - resume_t0, 3)

    return {
        "dry_run": False,
        "drain": drain_info,
        "stopped_services": stopped_services,
        "sleep_returncode": sleep_rc,
        "amd_dpm_applied": amd_dpm_applied,
        "gpu_power_caps_applied": gpu_power_caps_applied,
        "gpu_od_caps_applied": gpu_od_caps_applied,
        "pre_warmed_files": pre_warmed_files,
        "tuned_reapplied": tuned_reapplied,
        "restarted_services": restarted_services,
        "restart_errors": restart_errors,
        "bridge_readiness": bridge_readiness,
        "resume_timings_s": resume_timings_s,
    }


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

    # Unified sleep inhibition from smoothllm-admin (active ops, imminent scheduled windows, & managed ports)
    inhibit_state = read_sleep_inhibit_state(root=root)
    merged_ports = list(config.watched_tcp_ports)
    if inhibit_state and isinstance(inhibit_state.get("watched_ports"), list):
        for p_num in inhibit_state["watched_ports"]:
            try:
                p_int = int(p_num)
                if p_int not in merged_ports:
                    merged_ports.append(p_int)
            except (TypeError, ValueError):
                pass

    # Active TCP connections on inference / aimee-native / SSH ports
    active_conns = count_active_tcp_connections(merged_ports, root=root)
    if active_conns:
        desc = ", ".join(f"port {p} ({n})" for p, n in sorted(active_conns.items()))
        blockers.append(f"active TCP connections: {desc}")

    if inhibit_state and (inhibit_state.get("inhibited") or inhibit_state.get("inhibit_sleep")):
        for reason in inhibit_state.get("reasons") or ["managed operation or schedule active"]:
            blockers.append(f"managed sleep inhibitor: {reason}")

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
