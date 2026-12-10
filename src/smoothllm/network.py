"""Physical Ethernet network inspection and systemd-networkd static/DHCP configuration."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_NETWORKD_DIR = Path("/etc/systemd/network")
_IFACE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _run_cmd(args: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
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


def static_network_path(interface: str, networkd_dir: Path = DEFAULT_NETWORKD_DIR) -> Path:
    return networkd_dir / f"05-{interface}-static.network"


def parse_static_network_file(content: str) -> dict[str, Any]:
    """Parse a SmoothLLM systemd-networkd static .network file."""
    address: str | None = None
    gateway: str | None = None
    dns: list[str] = []
    metric: int | None = None
    section = ""

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if section == "Network":
            if key == "Address" and address is None:
                address = val
            elif key == "Gateway" and gateway is None:
                gateway = val
            elif key == "DNS":
                dns.extend(tok for tok in val.split() if tok)
        elif section == "Route":
            if key == "Gateway" and gateway is None:
                gateway = val
            elif key == "Metric":
                try:
                    metric = int(val)
                except ValueError:
                    pass

    return {
        "address": address,
        "gateway": gateway,
        "dns": dns,
        "metric": metric,
    }


def render_static_network_file(
    interface: str,
    address: str,
    gateway: str | None = None,
    dns: list[str] | None = None,
    metric: int | None = None,
) -> str:
    """Render a systemd-networkd static .network unit file."""
    lines = [
        "# Managed by smoothllm-admin",
        "[Match]",
        f"Name={interface}",
        "",
        "[Network]",
        f"Address={address}",
    ]
    if gateway and metric is None:
        lines.append(f"Gateway={gateway}")
    for server in dns or []:
        lines.append(f"DNS={server}")
    if gateway and metric is not None:
        lines.extend(
            [
                "",
                "[Route]",
                f"Gateway={gateway}",
                f"Metric={metric}",
            ]
        )
    elif metric is not None:
        lines.extend(
            [
                "",
                "[Route]",
                f"Metric={metric}",
            ]
        )
    lines.append("")
    return "\n".join(lines)


def _probe_ip_addrs() -> dict[str, list[dict[str, Any]]]:
    rc, out, _ = _run_cmd(["ip", "-j", "addr", "show"])
    if rc != 0 or not out:
        return {}
    try:
        data = json.loads(out)
    except ValueError:
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for entry in data:
        ifname = entry.get("ifname")
        if not ifname:
            continue
        addrs: list[dict[str, Any]] = []
        for info in entry.get("addr_info", []):
            local = info.get("local")
            prefix = info.get("prefixlen")
            if local is not None and prefix is not None:
                addrs.append(
                    {
                        "family": info.get("family"),
                        "address": f"{local}/{prefix}",
                        "local": local,
                        "prefixlen": prefix,
                        "scope": info.get("scope"),
                        "dynamic": bool(info.get("dynamic", False)),
                    }
                )
        result[ifname] = addrs
    return result


def _probe_default_routes() -> list[dict[str, Any]]:
    rc, out, _ = _run_cmd(["ip", "-j", "route", "show", "default"])
    if rc != 0 or not out:
        return []
    try:
        data = json.loads(out)
    except ValueError:
        return []
    routes: list[dict[str, Any]] = []
    for entry in data:
        routes.append(
            {
                "interface": entry.get("dev"),
                "gateway": entry.get("gateway"),
                "metric": entry.get("metric"),
                "protocol": entry.get("protocol"),
            }
        )
    return routes


def inspect_network(
    root: Path = Path("/"),
    networkd_dir: Path = DEFAULT_NETWORKD_DIR,
) -> dict[str, Any]:
    """Inspect physical wired Ethernet NICs, live IP/gateway state, and static networkd config."""
    net_dir = root / "sys/class/net"
    live_addrs = _probe_ip_addrs() if root == Path("/") else {}
    default_routes = _probe_default_routes() if root == Path("/") else []
    route_by_iface: dict[str, dict[str, Any]] = {}
    for route in default_routes:
        dev = route.get("interface")
        if dev and dev not in route_by_iface:
            route_by_iface[dev] = route

    interfaces: list[dict[str, Any]] = []
    if net_dir.is_dir():
        for iface_dir in sorted(net_dir.iterdir()):
            name = iface_dir.name
            if name == "lo":
                continue
            dev_dir = iface_dir / "device"
            if not dev_dir.exists():
                continue
            if (iface_dir / "wireless").exists():
                continue

            mac = _read_text(iface_dir / "address") or ""
            operstate = _read_text(iface_dir / "operstate") or "unknown"
            carrier_raw = _read_text(iface_dir / "carrier")
            speed_raw = _read_text(iface_dir / "speed")
            speed_mbps: int | None = None
            if speed_raw and speed_raw.lstrip("-").isdigit():
                spd = int(speed_raw)
                if spd > 0:
                    speed_mbps = spd
            duplex = _read_text(iface_dir / "duplex")
            driver_link = dev_dir / "driver"
            driver: str | None = None
            if driver_link.exists():
                try:
                    driver = driver_link.resolve().name
                except OSError:
                    driver = None

            cfg_path = static_network_path(name, networkd_dir=networkd_dir)
            static_cfg: dict[str, Any] | None = None
            mode = "dhcp"
            if cfg_path.is_file():
                mode = "static"
                static_cfg = {
                    "file": str(cfg_path),
                    **parse_static_network_file(cfg_path.read_text(encoding="utf-8", errors="replace")),
                }

            iface_route = route_by_iface.get(name)
            interfaces.append(
                {
                    "interface": name,
                    "mac": mac,
                    "operstate": operstate,
                    "carrier": carrier_raw == "1" if carrier_raw is not None else None,
                    "speed_mbps": speed_mbps,
                    "duplex": duplex,
                    "driver": driver,
                    "mode": mode,
                    "addresses": live_addrs.get(name, []),
                    "gateway": iface_route.get("gateway") if iface_route else None,
                    "metric": iface_route.get("metric") if iface_route else None,
                    "static_config": static_cfg,
                }
            )

    return {
        "schema_version": 1,
        "interfaces": interfaces,
        "default_routes": default_routes,
    }


def _normalize_dns(dns: str | list[str] | None) -> list[str]:
    if dns is None:
        return []
    raw_items: list[str]
    if isinstance(dns, str):
        raw_items = [tok.strip() for tok in re.split(r"[\s,]+", dns) if tok.strip()]
    elif isinstance(dns, list):
        raw_items = []
        for item in dns:
            if not isinstance(item, str):
                raise ValueError("DNS entries must be strings")
            for tok in re.split(r"[\s,]+", item):
                if tok.strip():
                    raw_items.append(tok.strip())
    else:
        raise ValueError("dns must be a list of IP strings or a string")

    validated: list[str] = []
    for entry in raw_items:
        ipaddress.ip_address(entry)
        validated.append(entry)
    return validated


def configure_interface(
    interface: str,
    mode: str,
    address: str | None = None,
    gateway: str | None = None,
    dns: str | list[str] | None = None,
    metric: int | None = None,
    dry_run: bool = False,
    root: Path = Path("/"),
    networkd_dir: Path = DEFAULT_NETWORKD_DIR,
) -> dict[str, Any]:
    """Configure a physical Ethernet interface as static or DHCP via systemd-networkd."""
    if not interface or not _IFACE_NAME_RE.match(interface):
        raise ValueError(f"Invalid interface name: {interface!r}")
    iface_dir = root / "sys/class/net" / interface
    if not iface_dir.exists() or not (iface_dir / "device").exists():
        raise ValueError(f"Physical network interface not found: {interface}")
    if (iface_dir / "wireless").exists():
        raise ValueError(f"Wireless interface is not supported: {interface}")

    if mode not in ("static", "dhcp"):
        raise ValueError("mode must be 'static' or 'dhcp'")

    cfg_path = static_network_path(interface, networkd_dir=networkd_dir)
    commands = [
        ["networkctl", "reload"],
        ["networkctl", "reconfigure", interface],
    ]

    if mode == "dhcp":
        if dry_run:
            return {
                "interface": interface,
                "mode": "dhcp",
                "dry_run": True,
                "config_path": str(cfg_path),
                "would_remove": cfg_path.exists(),
                "commands": commands,
            }
        removed = False
        if cfg_path.exists():
            cfg_path.unlink()
            removed = True
        for cmd in commands:
            rc, out, err = _run_cmd(cmd, timeout=15.0)
            if rc != 0:
                raise RuntimeError(f"Command {' '.join(cmd)} failed: {err or out}")
        return {
            "interface": interface,
            "mode": "dhcp",
            "dry_run": False,
            "config_path": str(cfg_path),
            "removed": removed,
            "commands": commands,
        }

    # mode == "static"
    if not address or "/" not in address:
        raise ValueError("static mode requires 'address' in CIDR notation (e.g. 192.168.1.252/23)")
    iface_net = ipaddress.ip_interface(address)
    normalized_address = str(iface_net)

    normalized_gw: str | None = None
    if gateway is not None and str(gateway).strip():
        gw_ip = ipaddress.ip_address(str(gateway).strip())
        if gw_ip.version != iface_net.version:
            raise ValueError("gateway IP version must match address IP version")
        normalized_gw = str(gw_ip)

    normalized_dns = _normalize_dns(dns)

    normalized_metric: int | None = None
    if metric is not None:
        normalized_metric = int(metric)
        if normalized_metric < 0:
            raise ValueError("metric must be >= 0")

    rendered = render_static_network_file(
        interface=interface,
        address=normalized_address,
        gateway=normalized_gw,
        dns=normalized_dns,
        metric=normalized_metric,
    )

    if dry_run:
        return {
            "interface": interface,
            "mode": "static",
            "dry_run": True,
            "config_path": str(cfg_path),
            "config_content": rendered,
            "commands": commands,
        }

    networkd_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".05-{interface}-", suffix=".tmp", dir=str(networkd_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, cfg_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    for cmd in commands:
        rc, out, err = _run_cmd(cmd, timeout=15.0)
        if rc != 0:
            raise RuntimeError(f"Command {' '.join(cmd)} failed: {err or out}")

    return {
        "interface": interface,
        "mode": "static",
        "dry_run": False,
        "config_path": str(cfg_path),
        "config_content": rendered,
        "commands": commands,
    }
