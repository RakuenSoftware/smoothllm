"""Constrained privileged host helper (smoothllm-hostctl) per ADR-0001.

Isolates allowlisted host mutations behind a local UNIX domain socket
(/run/smoothllm/hostctl.sock, 0660) with SO_PEERCRED verification, strict
allowlists, and zero shell interpolation.
"""

from __future__ import annotations

import argparse
import grp
import json
import os
import pwd
import re
import shutil
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smoothllm import __version__
from smoothllm.adapters.radiance import DEFAULT_RADIANCE_TUNE_DIR, plan_rad_tune_command
from smoothllm.aimee import (
    DEFAULT_AIMEE_CLI_BIN,
    DEFAULT_AIMEE_EMBEDDED_INSTALLER,
    DEFAULT_AIMEE_EMBEDDED_SOCKET,
    DEFAULT_AIMEE_NATIVE_BIN,
    DEFAULT_AIMEE_NATIVE_ROOT,
    DEFAULT_AIMEE_PROFILE_DIR,
    verify_embedded_uds_socket,
    verify_mtls_profile_dir,
)
from smoothllm.gpu_power import (
    apply_amd_overdrive_caps,
    apply_gpu_power_caps,
    restore_amd_overdrive_caps,
    restore_gpu_power_caps,
)
from smoothllm.power import AMD_DPM_POLICIES, apply_amd_dpm_policy, restore_amd_dpm_state

DEFAULT_HOSTCTL_SOCKET = Path("/run/smoothllm/hostctl.sock")
DEFAULT_DEPLOYMENTS_ETC_DIR = Path("/etc/smoothllm/deployments")
DEFAULT_AIMEE_NATIVE_ETC_DIR = Path("/etc/smoothllm/aimee-native")
DEFAULT_AIMEE_SLOTS_DIR = Path("/var/lib/smoothllm/aimee-native/slots")
DEFAULT_NETWORKD_DIR = Path("/etc/systemd/network")
_SAFE_IMAGE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{1,255}$")
_SAFE_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$")

_SHELL_META_RE = re.compile(r"[;&|`$><\\\n\r\x00]")
_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_FORBIDDEN_ENV_KEYS = frozenset({"HSA_OVERRIDE_GFX_VERSION", "LD_PRELOAD"})
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_IFACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,31}$")
_NETWORK_FILENAME_RE = re.compile(r"^[0-9]{2}-[A-Za-z0-9._-]+\.network$")

_EXACT_ALLOWED_UNITS = frozenset(
    {
        "smoothllm-aimee-server.service",
        "radiance.service",
        "smoothinfer.service",
        "smoothllm-radiance-ngram.service",
        "smoothllm-sleepd.service",
        "smoothllm-gateway.service",
        "aimee-native-radiance.service",
        "aimee-native-smoothinfer.service",
    }
)
_TEMPLATE_UNIT_RES = (
    re.compile(r"^smoothllm-deploy@[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.service$"),
    re.compile(r"^smoothllm-aimee-native@[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.service$"),
)
_ALLOWED_SYSTEMCTL_ACTIONS = frozenset(
    {"start", "stop", "restart", "enable", "disable", "is-active", "is-enabled", "reload-or-restart"}
)
_ALLOWED_APT_PACKAGE_RE = re.compile(
    r"^(?:smooth-radiance|smoothllm-(ui|aimee-cli|aimee-server|aimee-native|"
    r"backend-(llamacpp|radiance|smoothinfer)(-[a-z0-9-]+)?|"
    r"rocm-therock(-[a-z0-9-]+)?))$"
)
_ALLOWED_APT_ACTIONS = frozenset({"install", "upgrade", "remove", "rollback"})
_DEB_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+:~-]{0,63}$")


def _reject_shell_meta(value: str, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    if _SHELL_META_RE.search(value):
        raise ValueError(f"{field} contains forbidden shell metacharacters")
    return value


def _validate_argv_tokens(argv: Any, field: str) -> list[str]:
    if not isinstance(argv, list) or not argv:
        raise ValueError(f"{field} must be a non-empty list of strings")
    cleaned: list[str] = []
    for raw in argv:
        tok = _reject_shell_meta(str(raw), field)
        if any(ch.isspace() for ch in tok) or '"' in tok or "'" in tok:
            raise ValueError(f"{field} token {tok!r} contains forbidden whitespace or quotes")
        cleaned.append(tok)
    return cleaned


def _render_systemd_env_file(env_map: dict[str, Any] | None, *, extra_vars: dict[str, str] | None = None) -> str:
    lines: list[str] = []
    if env_map is not None:
        if not isinstance(env_map, dict):
            raise ValueError("env must be a JSON object")
        for key, val in sorted(env_map.items()):
            k = str(key)
            if not _ENV_KEY_RE.fullmatch(k):
                raise ValueError(f"invalid systemd environment variable name {k!r}")
            if k in _FORBIDDEN_ENV_KEYS:
                raise PermissionError(f"environment variable {k!r} is forbidden by SmoothLLM runtime policy")
            v = str(val)
            if _SHELL_META_RE.search(v) or '"' in v:
                raise ValueError(f"environment variable {k!r} contains forbidden characters")
            lines.append(f'{k}="{v}"')
    if extra_vars:
        for key, val in sorted(extra_vars.items()):
            lines.append(f'{key}="{val}"')
    return "\n".join(lines) + ("\n" if lines else "")


def validate_unit_name(unit: str) -> str:
    _reject_shell_meta(unit, "unit")
    if ".." in unit or "/" in unit:
        raise ValueError(f"unit {unit!r} contains forbidden path characters")
    if unit in _EXACT_ALLOWED_UNITS:
        return unit
    for pattern in _TEMPLATE_UNIT_RES:
        if pattern.fullmatch(unit):
            return unit
    raise PermissionError(f"systemd unit {unit!r} is not on the smoothllm-hostctl allowlist")


def validate_apt_package(package: str) -> str:
    _reject_shell_meta(package, "package")
    if not _ALLOWED_APT_PACKAGE_RE.fullmatch(package):
        raise PermissionError(
            f"APT package {package!r} is not an allowlisted SmoothLLM backend/UI/Aimee package"
        )
    return package


def validate_apt_package_spec(spec: str) -> str:
    """Validate an allowlisted APT package name or pinned pkg=version spec for rollback."""
    _reject_shell_meta(spec, "package")
    if "=" in spec:
        pkg, ver = spec.split("=", 1)
        validate_apt_package(pkg)
        if not _DEB_VERSION_RE.fullmatch(ver):
            raise ValueError(f"invalid Debian package version {ver!r}")
        return f"{pkg}={ver}"
    return validate_apt_package(spec)


def validate_profile_name(profile: str) -> str:
    _reject_shell_meta(profile, "profile")
    if ".." in profile or "/" in profile or not _SAFE_ID_RE.fullmatch(profile):
        raise ValueError(f"invalid TuneD profile name {profile!r}")
    return profile


def validate_interface_name(iface: str) -> str:
    _reject_shell_meta(iface, "interface")
    if ".." in iface or "/" in iface or not _SAFE_IFACE_RE.fullmatch(iface):
        raise ValueError(f"invalid network interface name {iface!r}")
    return iface


def validate_networkd_filename(filename: str) -> str:
    _reject_shell_meta(filename, "filename")
    if ".." in filename or "/" in filename or "\\" in filename:
        raise ValueError(f"networkd filename {filename!r} contains forbidden path traversal")
    if not _NETWORK_FILENAME_RE.fullmatch(filename):
        raise ValueError(
            f"networkd filename {filename!r} must match NN-<name>.network"
        )
    return filename


def validate_deployment_id(deployment_id: str) -> str:
    _reject_shell_meta(deployment_id, "deployment_id")
    if ".." in deployment_id or "/" in deployment_id or not _SAFE_ID_RE.fullmatch(deployment_id):
        raise ValueError(f"invalid deployment_id {deployment_id!r}")
    return deployment_id


def _run_exec(
    argv: list[str],
    *,
    timeout: float = 60.0,
    stdin_text: str | None = None,
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    if not shutil.which(argv[0]) and not Path(argv[0]).is_file():
        return 127, "", f"{argv[0]} not found"
    run_env: dict[str, str] | None = None
    if env_extra:
        run_env = dict(os.environ)
        run_env.update(env_extra)
    try:
        proc = subprocess.run(
            argv,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=run_env,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def _chown_if_exists(path: Path, user_name: str, group_name: str) -> None:
    """Apply system user/group ownership when running privileged and accounts exist."""
    try:
        uid = pwd.getpwnam(user_name).pw_uid
        gid = grp.getgrnam(group_name).gr_gid
        os.chown(path, uid, gid)
    except (KeyError, PermissionError, OSError):
        pass


def validate_endpoint_host(host: str) -> str:
    _reject_shell_meta(host, "endpoint_host")
    if ".." in host or "/" in host or not _SAFE_HOSTNAME_RE.fullmatch(host):
        raise ValueError(f"invalid Aimee endpoint hostname {host!r}")
    return host


def _atomic_write(path: Path, content: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".hostctl-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass
class HostCtlConfig:
    socket_path: Path = DEFAULT_HOSTCTL_SOCKET
    system_root: Path = Path("/")
    networkd_dir: Path = DEFAULT_NETWORKD_DIR
    deployments_etc_dir: Path = DEFAULT_DEPLOYMENTS_ETC_DIR
    aimee_native_etc_dir: Path = DEFAULT_AIMEE_NATIVE_ETC_DIR
    aimee_slots_dir: Path = DEFAULT_AIMEE_SLOTS_DIR
    aimee_client_dir: Path = DEFAULT_AIMEE_PROFILE_DIR
    aimee_cli_bin: Path = DEFAULT_AIMEE_CLI_BIN
    aimee_embedded_installer: Path = DEFAULT_AIMEE_EMBEDDED_INSTALLER
    allowed_uids: tuple[int, ...] | None = None
    allowed_gids: tuple[int, ...] | None = None


class HostCtlDispatcher:
    """Validates and executes strictly allowlisted privileged host operations."""

    def __init__(self, config: HostCtlConfig | None = None) -> None:
        self.config = config or HostCtlConfig()

    def dispatch(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise ValueError("request must be a JSON object")
        action = request.get("action")
        if not isinstance(action, str) or not action:
            raise ValueError("field 'action' is required")
        dry_run = bool(request.get("dry_run", False))

        if action == "ping":
            return {"ok": True, "service": "smoothllm-hostctl", "version": __version__}

        if action == "systemctl":
            sub = str(request.get("subaction") or "")
            if sub not in _ALLOWED_SYSTEMCTL_ACTIONS:
                raise PermissionError(f"disallowed systemctl action {sub!r}")
            unit = validate_unit_name(str(request.get("unit") or ""))
            argv = ["systemctl", sub, unit]
            if dry_run:
                return {"ok": True, "dry_run": True, "argv": argv, "unit": unit}
            rc, out, err = _run_exec(argv, timeout=60.0)
            return {"ok": rc == 0, "returncode": rc, "stdout": out, "stderr": err, "argv": argv}

        if action == "tuned_profile":
            profile = validate_profile_name(str(request.get("profile") or ""))
            argv = ["tuned-adm", "profile", profile]
            if dry_run:
                return {"ok": True, "dry_run": True, "argv": argv, "profile": profile}
            rc, out, err = _run_exec(argv, timeout=30.0)
            return {"ok": rc == 0, "returncode": rc, "stdout": out, "stderr": err, "argv": argv}

        if action == "wol_enable":
            iface = validate_interface_name(str(request.get("interface") or ""))
            argv = ["ethtool", "-s", iface, "wol", "g"]
            wakeup_path = self.config.system_root / "sys/class/net" / iface / "device/power/wakeup"
            if dry_run:
                return {"ok": True, "dry_run": True, "argv": argv, "interface": iface, "wakeup_path": str(wakeup_path)}
            rc, out, err = _run_exec(argv, timeout=15.0)
            wakeup_written = False
            if rc == 0 and wakeup_path.exists():
                try:
                    wakeup_path.write_text("enabled\n", encoding="utf-8")
                    wakeup_written = True
                except OSError:
                    wakeup_written = False
            return {
                "ok": rc == 0,
                "returncode": rc,
                "stdout": out,
                "stderr": err,
                "argv": argv,
                "pci_wakeup_enabled": wakeup_written,
            }

        if action == "network_write":
            filename = validate_networkd_filename(str(request.get("filename") or ""))
            content = request.get("content")
            if not isinstance(content, str) or not content.strip():
                raise ValueError("network_write requires non-empty 'content'")
            target = (self.config.networkd_dir / filename).resolve()
            base = self.config.networkd_dir.resolve()
            if target.parent != base:
                raise PermissionError("path traversal outside networkd directory rejected")
            if dry_run:
                return {"ok": True, "dry_run": True, "path": str(target)}
            _atomic_write(target, content, mode=0o644)
            return {"ok": True, "dry_run": False, "path": str(target)}

        if action == "network_remove":
            filename = validate_networkd_filename(str(request.get("filename") or ""))
            target = (self.config.networkd_dir / filename).resolve()
            base = self.config.networkd_dir.resolve()
            if target.parent != base:
                raise PermissionError("path traversal outside networkd directory rejected")
            if dry_run:
                return {"ok": True, "dry_run": True, "path": str(target), "would_remove": target.exists()}
            removed = False
            if target.exists():
                target.unlink()
                removed = True
            return {"ok": True, "dry_run": False, "path": str(target), "removed": removed}

        if action == "network_reconfigure":
            iface = validate_interface_name(str(request.get("interface") or ""))
            cmds = [["networkctl", "reload"], ["networkctl", "reconfigure", iface]]
            if dry_run:
                return {"ok": True, "dry_run": True, "commands": cmds, "interface": iface}
            for cmd in cmds:
                rc, out, err = _run_exec(cmd, timeout=15.0)
                if rc != 0:
                    return {"ok": False, "returncode": rc, "stdout": out, "stderr": err, "argv": cmd}
            return {"ok": True, "dry_run": False, "commands": cmds, "interface": iface}

        if action == "amd_dpm":
            policy = str(request.get("policy") or "")
            state_path = self.config.system_root / "run/smoothllm/amd-dpm-state.json"
            if policy == "restore":
                if dry_run:
                    return {"ok": True, "dry_run": True, "policy": "restore", "state_path": str(state_path)}
                return restore_amd_dpm_state(root=self.config.system_root, state_path=state_path)
            if policy not in AMD_DPM_POLICIES:
                raise ValueError(f"unsupported AMD DPM policy {policy!r}")
            if dry_run:
                return {"ok": True, "dry_run": True, "policy": policy, "state_path": str(state_path)}
            return apply_amd_dpm_policy(
                policy=policy,
                root=self.config.system_root,
                state_path=state_path,
            )

        if action == "gpu_power_cap":
            subaction = str(request.get("subaction") or "")
            state_path = self.config.system_root / "run/smoothllm/gpu-power-cap-state.json"
            if subaction == "restore":
                raw_targets = request.get("targets")
                targets = (
                    [str(t) for t in raw_targets if str(t).strip()]
                    if isinstance(raw_targets, list)
                    else None
                )
                return restore_gpu_power_caps(
                    targets=targets,
                    use_hardware_default=bool(request.get("use_hardware_default", False)),
                    root=self.config.system_root,
                    state_path=state_path,
                    dry_run=dry_run,
                )
            if subaction == "set":
                raw_caps = request.get("caps")
                if not isinstance(raw_caps, dict) or not raw_caps:
                    raise ValueError("gpu_power_cap 'set' requires a non-empty 'caps' mapping")
                caps = {str(k): float(v) for k, v in raw_caps.items()}
                return apply_gpu_power_caps(
                    caps,
                    root=self.config.system_root,
                    state_path=state_path,
                    dry_run=dry_run,
                )
            raise ValueError(f"unsupported gpu_power_cap subaction {subaction!r}")

        if action == "amd_overdrive":
            subaction = str(request.get("subaction") or "")
            state_path = self.config.system_root / "run/smoothllm/gpu-od-state.json"
            if subaction == "restore":
                raw_targets = request.get("targets")
                targets = (
                    [str(t) for t in raw_targets if str(t).strip()]
                    if isinstance(raw_targets, list)
                    else None
                )
                return restore_amd_overdrive_caps(
                    targets=targets,
                    root=self.config.system_root,
                    state_path=state_path,
                    dry_run=dry_run,
                )
            if subaction == "set":
                raw_od = request.get("od_caps")
                if not isinstance(raw_od, dict) or not raw_od:
                    raise ValueError("amd_overdrive 'set' requires a non-empty 'od_caps' mapping")
                parsed_od: dict[str, dict[str, int]] = {}
                for sel, spec in raw_od.items():
                    if not isinstance(spec, dict):
                        raise ValueError(f"amd_overdrive spec for {sel!r} must be an object")
                    entry: dict[str, int] = {}
                    if "max_sclk_mhz" in spec and spec["max_sclk_mhz"] is not None:
                        entry["max_sclk_mhz"] = int(spec["max_sclk_mhz"])
                    if "voltage_offset_mv" in spec and spec["voltage_offset_mv"] is not None:
                        entry["voltage_offset_mv"] = int(spec["voltage_offset_mv"])
                    parsed_od[str(sel)] = entry
                return apply_amd_overdrive_caps(
                    parsed_od,
                    root=self.config.system_root,
                    state_path=state_path,
                    dry_run=dry_run,
                )
            raise ValueError(f"unsupported amd_overdrive subaction {subaction!r}")

        if action == "rad_tune":
            arch = str(request.get("arch") or "").strip().lower()
            _reject_shell_meta(arch, "arch")
            tune_dir = self.config.system_root / str(DEFAULT_RADIANCE_TUNE_DIR).lstrip("/")
            plan = plan_rad_tune_command(
                arch=arch,
                tune_dir=tune_dir,
            )
            if dry_run:
                return {"ok": True, "dry_run": True, **plan}
            if not plan["installed"]:
                return {
                    "ok": False,
                    "error": f"rad-tune binary not found at {plan['binary']}",
                    **plan,
                }
            tune_dir.mkdir(parents=True, exist_ok=True)
            out_path = Path(plan["output_db"])
            tmp_path = tune_dir / f".{arch}.db.tmp"
            argv = [plan["binary"], "--output", str(tmp_path)]
            rc, out, err = _run_exec(argv, timeout=600.0, env_extra=plan["env"])
            if rc == 0 and tmp_path.is_file():
                os.chmod(tmp_path, 0o644)
                os.replace(tmp_path, out_path)
            else:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return {
                "ok": rc == 0 and out_path.is_file(),
                "returncode": rc,
                "stdout": out,
                "stderr": err,
                **plan,
            }

        if action == "apt":
            sub = str(request.get("subaction") or "")
            if sub not in _ALLOWED_APT_ACTIONS:
                raise PermissionError(f"disallowed apt action {sub!r}")
            raw_pkgs = request.get("packages")
            if not isinstance(raw_pkgs, list) or not raw_pkgs:
                raise ValueError("apt requires a non-empty list of packages")
            if sub == "rollback":
                pkgs = [validate_apt_package_spec(str(p)) for p in raw_pkgs]
                argv = ["apt-get", "install", "-y", "--no-install-recommends", "--allow-downgrades", *pkgs]
            else:
                pkgs = [validate_apt_package(str(p)) for p in raw_pkgs]
                if sub == "install":
                    argv = ["apt-get", "install", "-y", "--no-install-recommends", *pkgs]
                elif sub == "upgrade":
                    argv = ["apt-get", "install", "-y", "--only-upgrade", *pkgs]
                else:
                    argv = ["apt-get", "remove", "-y", *pkgs]
            if dry_run:
                return {"ok": True, "dry_run": True, "argv": argv, "packages": pkgs}
            rc, out, err = _run_exec(argv, timeout=300.0)
            return {"ok": rc == 0, "returncode": rc, "stdout": out, "stderr": err, "argv": argv}

        if action == "dpkg_versions":
            raw_pkgs = request.get("packages")
            if not isinstance(raw_pkgs, list) or not raw_pkgs:
                raise ValueError("dpkg_versions requires a non-empty list of packages")
            pkgs = [validate_apt_package(str(p)) for p in raw_pkgs]
            versions: dict[str, str] = {}
            for pkg in pkgs:
                rc, out, _ = _run_exec(["dpkg-query", "-W", "-f=${Status}\t${Version}\n", pkg], timeout=10.0)
                if rc == 0 and "\t" in out:
                    status_str, ver_str = out.strip().split("\t", 1)
                    if "install ok installed" in status_str and ver_str.strip():
                        versions[pkg] = ver_str.strip()
            return {"ok": True, "versions": versions}

        if action == "journal_logs":
            unit = validate_unit_name(str(request.get("unit") or ""))
            lines = max(1, min(500, int(request.get("lines") or 100)))
            argv = ["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "--output=short-iso"]
            if dry_run:
                return {"ok": True, "dry_run": True, "unit": unit, "lines": lines, "argv": argv}
            rc, out, err = _run_exec(argv, timeout=15.0)
            return {
                "ok": rc == 0,
                "unit": unit,
                "lines": lines,
                "logs": out if rc == 0 else err,
                "returncode": rc,
            }

        if action == "write_deployment_spec":
            dep_id = validate_deployment_id(str(request.get("deployment_id") or ""))
            files = request.get("files") or {}
            argv = request.get("argv")
            env_map = request.get("env")
            aimee_native = request.get("aimee_native")
            if not isinstance(files, dict):
                raise ValueError("write_deployment_spec 'files' must be a mapping")
            if not files and argv is None and aimee_native is None:
                raise ValueError("write_deployment_spec requires 'files', 'argv', or 'aimee_native'")

            root_base = self.config.deployments_etc_dir.resolve()
            base = (root_base / dep_id).resolve()
            if root_base not in base.parents:
                raise PermissionError("deployment path escapes deployments directory")

            written: list[str] = []
            for rel_name, file_content in files.items():
                _reject_shell_meta(str(rel_name), "filename")
                if ".." in str(rel_name) or "/" in str(rel_name) or "\\" in str(rel_name):
                    raise PermissionError(f"invalid deployment config filename {rel_name!r}")
                if not isinstance(file_content, str):
                    raise ValueError(f"file content for {rel_name!r} must be a string")
                target = (base / str(rel_name)).resolve()
                if target.parent != base:
                    raise PermissionError("path traversal rejected in deployment spec")
                written.append(str(target))
                if not dry_run:
                    _atomic_write(target, file_content, mode=0o640)

            if argv is not None:
                cleaned_argv = _validate_argv_tokens(argv, "argv")
                dep_env_path = (root_base / f"{dep_id}.env").resolve()
                if dep_env_path.parent != root_base:
                    raise PermissionError("deployment env path escapes deployments directory")
                dep_env_text = _render_systemd_env_file(
                    env_map if isinstance(env_map, dict) else {},
                    extra_vars={"SMOOTHLLM_EXEC_ARGV": " ".join(cleaned_argv)},
                )
                written.append(str(dep_env_path))
                if not dry_run:
                    _atomic_write(dep_env_path, dep_env_text, mode=0o640)

            if isinstance(aimee_native, dict) and aimee_native.get("enabled"):
                bridge_argv = _validate_argv_tokens(aimee_native.get("argv"), "aimee_native.argv")
                bridge_args = bridge_argv[1:] if len(bridge_argv) > 1 else bridge_argv
                an_root = self.config.aimee_native_etc_dir.resolve()
                an_env_path = (an_root / f"{dep_id}.env").resolve()
                if an_env_path.parent != an_root:
                    raise PermissionError("aimee-native env path escapes aimee-native directory")
                an_env_text = _render_systemd_env_file(
                    aimee_native.get("env") if isinstance(aimee_native.get("env"), dict) else {},
                    extra_vars={"AIMEE_NATIVE_ARGS": " ".join(bridge_args)},
                )
                written.append(str(an_env_path))
                if not dry_run:
                    _atomic_write(an_env_path, an_env_text, mode=0o640)
                    # Provision llama.cpp slot snapshot directory when serve-llamacpp uses --slot-save-dir
                    if "--slot-save-dir" in bridge_args:
                        slot_dir = (self.config.aimee_slots_dir / dep_id).resolve()
                        slots_root = self.config.aimee_slots_dir.resolve()
                        if slot_dir.parent == slots_root:
                            slot_dir.mkdir(parents=True, exist_ok=True)
                            os.chmod(slot_dir, 0o770)
                            _chown_if_exists(slot_dir, "smoothllm-aimee-native", "smoothllm-admin")
            elif not dry_run and ("aimee_native" in request):
                an_root = self.config.aimee_native_etc_dir.resolve()
                stale_an_env = (an_root / f"{dep_id}.env").resolve()
                if stale_an_env.parent == an_root and stale_an_env.is_file():
                    stale_an_env.unlink(missing_ok=True)

            return {"ok": True, "dry_run": dry_run, "files": written}

        if action == "verify_aimee_mtls":
            raw_dir = str(request.get("profile_dir") or self.config.aimee_client_dir)
            _reject_shell_meta(raw_dir, "profile_dir")
            base = self.config.aimee_client_dir.resolve()
            target = Path(raw_dir).resolve()
            if target != base and base not in target.parents:
                raise PermissionError("profile_dir escapes configured aimee_client_dir")
            mtls = verify_mtls_profile_dir(target)
            return {"ok": True, **mtls}

        if action == "aimee_enroll":
            mode = str(request.get("mode") or "local").strip()
            if mode not in ("local", "remote"):
                raise ValueError("aimee_enroll mode must be 'local' or 'remote'")
            host = validate_endpoint_host(str(request.get("endpoint_host") or "127.0.0.1").strip())
            port = int(request.get("endpoint_port") or 8743)
            if port < 1 or port > 65535:
                raise ValueError("aimee_enroll endpoint_port must be between 1 and 65535")
            raw_dir = str(request.get("profile_dir") or self.config.aimee_client_dir)
            _reject_shell_meta(raw_dir, "profile_dir")
            base = self.config.aimee_client_dir.resolve()
            target = Path(raw_dir).resolve()
            if target != base and base not in target.parents:
                raise PermissionError("profile_dir escapes configured aimee_client_dir")
            invitation = request.get("invitation_token")
            if mode == "remote":
                if not isinstance(invitation, str) or not invitation.strip():
                    raise ValueError("remote aimee_enroll requires a non-empty single-use invitation_token")
                if "\n" in invitation or "\r" in invitation or "\x00" in invitation:
                    raise ValueError("invitation_token contains forbidden control characters")

            use_embedded_installer = self.config.aimee_embedded_installer.is_file() or bool(
                shutil.which(str(self.config.aimee_embedded_installer))
            )
            endpoint_url = f"https://{host}:{port}"
            env_extra: dict[str, str] | None = None
            if use_embedded_installer:
                argv = [
                    str(self.config.aimee_embedded_installer),
                    "hookup",
                    "--smoothllm",
                    "--non-interactive",
                    "--json",
                    "--mode",
                    mode,
                    "--endpoint",
                    endpoint_url,
                    "--profile-dir",
                    str(target),
                ]
                if mode == "remote":
                    argv.append("--invitation-stdin")
            else:
                argv = [
                    str(self.config.aimee_cli_bin),
                    "remote",
                    "set",
                    endpoint_url,
                ]
                if mode == "remote":
                    argv.append("--token-stdin")
                env_extra = {"AIMEE_HOME": str(target)}

            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "mode": mode,
                    "endpoint": endpoint_url,
                    "profile_dir": str(target),
                    "installer_used": use_embedded_installer,
                    "argv": argv,
                }

            target.mkdir(parents=True, exist_ok=True)
            os.chmod(target, 0o700)
            _chown_if_exists(target, "smoothllm-aimee-native", "smoothllm-aimee-native")
            stdin_payload = f"{invitation.strip()}\n" if mode == "remote" and isinstance(invitation, str) else None
            rc, out, err = _run_exec(argv, timeout=60.0, stdin_text=stdin_payload, env_extra=env_extra)
            if rc == 0 and not use_embedded_installer and mode == "remote":
                _run_exec(
                    [str(self.config.aimee_cli_bin), "remote", "enroll"],
                    timeout=30.0,
                    env_extra=env_extra,
                )
            if rc == 0:
                for rel in ("remote.conf", "tls/client.crt", "tls/client.key", "remote-ca.pem"):
                    fpath = target / rel
                    if fpath.is_file() and not fpath.is_symlink():
                        os.chmod(fpath, 0o600)
                        _chown_if_exists(fpath, "smoothllm-aimee-native", "smoothllm-aimee-native")
            if rc == 0:
                if mode == "local":
                    try:
                        from smoothllm.aimee_embedded import ensure_aimee_native_embedded_uds_config

                        ensure_aimee_native_embedded_uds_config(
                            native_root=DEFAULT_AIMEE_NATIVE_ROOT,
                            socket_path=DEFAULT_AIMEE_EMBEDDED_SOCKET,
                            profile_dir=target,
                        )
                    except Exception:
                        pass
                elif mode == "remote" and DEFAULT_AIMEE_NATIVE_BIN.is_file():
                    _run_exec(
                        [
                            str(DEFAULT_AIMEE_NATIVE_BIN),
                            "--root",
                            str(DEFAULT_AIMEE_NATIVE_ROOT),
                            "connect-aimee",
                            "--aimee-home",
                            str(target),
                        ],
                        timeout=20.0,
                    )
            mtls = verify_mtls_profile_dir(target)
            embedded_uds = verify_embedded_uds_socket(DEFAULT_AIMEE_EMBEDDED_SOCKET) if mode == "local" else None
            return {
                "ok": rc == 0,
                "returncode": rc,
                "stdout": out,
                "stderr": err,
                "mode": mode,
                "endpoint": f"unix:{DEFAULT_AIMEE_EMBEDDED_SOCKET}" if (mode == "local" and embedded_uds and embedded_uds["ready"]) else endpoint_url,
                "profile_dir": str(target),
                "installer_used": use_embedded_installer,
                "mtls_profile": mtls,
                "embedded_uds": embedded_uds,
            }

        if action == "aimee_embedded_install":
            installer = self.config.aimee_embedded_installer
            argv = [
                str(installer),
                "install",
                "--smoothllm",
                "--non-interactive",
                "--json",
            ]
            image_ref = request.get("from_image")
            if image_ref is not None:
                ref = _reject_shell_meta(str(image_ref).strip(), "from_image")
                if not _SAFE_IMAGE_REF_RE.fullmatch(ref):
                    raise ValueError(f"invalid OCI image reference {ref!r}")
                argv.extend(["--from-image", ref])
            upstream_host = request.get("upstream_host")
            if upstream_host is not None and str(upstream_host).strip():
                uhost = validate_endpoint_host(str(upstream_host).strip())
                uport = int(request.get("upstream_port") or 8743)
                if uport < 1 or uport > 65535:
                    raise ValueError("upstream_port must be between 1 and 65535")
                argv.extend(["--upstream-url", f"https://{uhost}:{uport}"])
            if bool(request.get("setup_local_postgres", False)):
                argv.append("--setup-local-postgres")
            if dry_run:
                argv.append("--dry-run")
                return {
                    "ok": True,
                    "dry_run": True,
                    "installer": str(installer),
                    "argv": argv,
                }
            rc, out, err = _run_exec(argv, timeout=600.0)
            return {
                "ok": rc == 0,
                "returncode": rc,
                "stdout": out,
                "stderr": err,
                "installer": str(installer),
            }

        raise PermissionError(f"unknown or disallowed hostctl action {action!r}")


def get_peer_credentials(sock: socket.socket) -> tuple[int, int, int] | None:
    """Read (pid, uid, gid) from a connected UNIX socket via SO_PEERCRED on Linux."""
    if not hasattr(socket, "SO_PEERCRED"):
        return None
    try:
        creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, gid = struct.unpack("3i", creds)
        return pid, uid, gid
    except OSError:
        return None


class _HostCtlHandler(socketserver.StreamRequestHandler):
    server: HostCtlServer  # type: ignore[assignment]

    def handle(self) -> None:
        creds = get_peer_credentials(self.request)
        if creds is not None:
            _pid, uid, gid = creds
            cfg = self.server.config
            if cfg.allowed_uids is not None and uid not in cfg.allowed_uids:
                self._reply({"ok": False, "error": f"peer uid {uid} not authorized"})
                return
            if cfg.allowed_gids is not None and gid not in cfg.allowed_gids:
                self._reply({"ok": False, "error": f"peer gid {gid} not authorized"})
                return

        raw = self.rfile.readline(256 * 1024)
        if not raw:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._reply({"ok": False, "error": "invalid JSON request"})
            return

        try:
            res = self.server.dispatcher.dispatch(req)
        except PermissionError as exc:
            self._reply({"ok": False, "error": str(exc), "code": "forbidden"})
            return
        except (ValueError, TypeError) as exc:
            self._reply({"ok": False, "error": str(exc), "code": "bad_request"})
            return
        except OSError as exc:
            self._reply({"ok": False, "error": str(exc), "code": "io_error"})
            return

        self._reply(res)

    def _reply(self, payload: dict[str, Any]) -> None:
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self.wfile.write(line)
        self.wfile.flush()


class HostCtlServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True

    def __init__(self, config: HostCtlConfig) -> None:
        self.config = config
        self.dispatcher = HostCtlDispatcher(config)
        config.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if config.socket_path.exists():
            config.socket_path.unlink()
        super().__init__(str(config.socket_path), _HostCtlHandler)
        os.chmod(config.socket_path, 0o660)


class HostCtlClient:
    """Thin UNIX socket client used by smoothllm-admin to invoke smoothllm-hostctl."""

    def __init__(self, socket_path: Path = DEFAULT_HOSTCTL_SOCKET, timeout: float = 30.0) -> None:
        self.socket_path = Path(socket_path)
        self.timeout = timeout

    def is_available(self) -> bool:
        return self.socket_path.exists()

    def call(self, payload: dict[str, Any]) -> dict[str, Any]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(self.timeout)
            sock.connect(str(self.socket_path))
            wire = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
            sock.sendall(wire)
            chunks: list[bytes] = []
            while True:
                buf = sock.recv(65536)
                if not buf:
                    break
                chunks.append(buf)
                if b"\n" in buf:
                    break
        raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
        if not raw:
            raise RuntimeError("empty response from smoothllm-hostctl")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise RuntimeError("invalid non-object response from smoothllm-hostctl")
        return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-hostctl",
        description="Constrained privileged host mutation helper for SmoothLLM.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--socket",
        default=str(DEFAULT_HOSTCTL_SOCKET),
        help="UNIX domain socket path (default: /run/smoothllm/hostctl.sock)",
    )
    parser.add_argument(
        "--allow-uid",
        type=int,
        action="append",
        help="Restrict peer access to specified UID(s) via SO_PEERCRED",
    )
    parser.add_argument(
        "--allow-gid",
        type=int,
        action="append",
        help="Restrict peer access to specified GID(s) via SO_PEERCRED",
    )
    parser.add_argument(
        "--allow-group",
        action="append",
        help="Restrict peer access to specified Unix group name(s) via SO_PEERCRED",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    gids: list[int] = list(args.allow_gid or [])
    for group_name in args.allow_group or []:
        gids.append(grp.getgrnam(group_name).gr_gid)
    cfg = HostCtlConfig(
        socket_path=Path(args.socket),
        allowed_uids=tuple(args.allow_uid) if args.allow_uid else None,
        allowed_gids=tuple(sorted(set(gids))) if gids else None,
    )
    server = HostCtlServer(cfg)

    def _stop(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    print(f"smoothllm-hostctl {__version__} listening on {cfg.socket_path}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        try:
            cfg.socket_path.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
