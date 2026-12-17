"""Radiance inference server configuration inspection, validation, and systemd control."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

DEFAULT_RADIANCE_CONFIG_PATH = Path("/etc/smoothllm/radiance.yaml")
DEFAULT_RADIANCE_BINARY = Path("/opt/radiance/bin/radiance")
RADIANCE_SERVICE_UNIT = "radiance.service"

VALID_KV_CACHE_DTYPES = ("f16", "bf16", "i8", "fp8", "q8_0", "f32")
VALID_SERVICE_ACTIONS = ("start", "stop", "restart", "enable", "disable")
_TOP_LEVEL_KV_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")
_INDENTED_KV_RE = re.compile(r"^(\s*)([A-Za-z0-9_-]+)\s*:\s*(.*)$")


def _run_cmd(args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    if not shutil.which(args[0]) and not Path(args[0]).is_file():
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


def _strip_inline_comment(raw: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(raw):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or raw[idx - 1].isspace():
                return raw[:idx].strip()
    return raw.strip()


def _parse_yaml_scalar(val: str) -> Any:
    cleaned = _strip_inline_comment(val)
    if not cleaned:
        return ""
    if (cleaned.startswith('"') and cleaned.endswith('"')) or (
        cleaned.startswith("'") and cleaned.endswith("'")
    ):
        return cleaned[1:-1]
    lower = cleaned.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "~"):
        return None
    if re.fullmatch(r"-?[0-9]+", cleaned):
        return int(cleaned)
    if re.fullmatch(r"-?[0-9]+\.[0-9]+", cleaned):
        return float(cleaned)
    return cleaned


def _format_yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if any(ch in text for ch in (":", "#", "{", "}", "[", "]", ",")) or text != text.strip():
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def parse_radiance_yaml_all_models(content: str) -> dict[str, Any]:
    """Parse structured Radiance YAML preserving server settings and ALL sibling models.

    Unlike legacy parse_radiance_yaml(), this never drops sibling models under `models:`
    and supports non-destructive fleet adoption (ADR-0002).
    """
    server: dict[str, Any] = {}
    models: dict[str, dict[str, Any]] = {}
    top_level: dict[str, Any] = {}
    section: str | None = None
    active_model: str | None = None
    model_indent: int | None = None

    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _INDENTED_KV_RE.match(raw_line)
        if not match:
            continue
        indent_str, key, raw_val = match.group(1), match.group(2), match.group(3)
        indent = len(indent_str)
        val_clean = _strip_inline_comment(raw_val)

        if indent == 0:
            active_model = None
            model_indent = None
            if not val_clean:
                section = key
            else:
                section = None
                top_level[key] = _parse_yaml_scalar(raw_val)
            continue

        if section == "server" and val_clean:
            server[key] = _parse_yaml_scalar(raw_val)
        elif section == "models":
            if active_model is None or (model_indent is not None and indent <= model_indent):
                if not val_clean:
                    active_model = key
                    model_indent = indent
                    models.setdefault(active_model, {})
                else:
                    active_model = None
                    model_indent = None
            elif active_model is not None and val_clean:
                models[active_model][key] = _parse_yaml_scalar(raw_val)

    return {
        "server": server,
        "models": models,
        "top_level": top_level,
    }


def snapshot_radiance_config(
    config_path: Path = DEFAULT_RADIANCE_CONFIG_PATH,
    snapshot_dir: Path | None = None,
) -> Path | None:
    """Create a timestamped non-destructive backup snapshot of an existing radiance.yaml."""
    if not config_path.is_file():
        return None
    target_dir = snapshot_dir or (config_path.parent / "snapshots")
    target_dir.mkdir(parents=True, exist_ok=True)
    snap_path = target_dir / f"{config_path.name}.{int(time.time())}.bak"
    shutil.copy2(config_path, snap_path)
    return snap_path


def parse_radiance_yaml(content: str) -> dict[str, Any]:
    """Parse key/value pairs from flat or nested (`server:` / `models:`) Radiance YAML."""
    parsed: dict[str, Any] = {}
    section: str | None = None
    active_model: str | None = None
    model_indent: int | None = None

    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _INDENTED_KV_RE.match(raw_line)
        if not match:
            continue
        indent_str, key, raw_val = match.group(1), match.group(2), match.group(3)
        indent = len(indent_str)
        val_clean = _strip_inline_comment(raw_val)

        if indent == 0:
            active_model = None
            model_indent = None
            if not val_clean:
                section = key
            else:
                section = None
                parsed[key] = _parse_yaml_scalar(raw_val)
            continue

        if section == "server" and val_clean:
            parsed.setdefault(key, _parse_yaml_scalar(raw_val))
        elif section == "models":
            if active_model is None and not val_clean:
                active_model = key
                model_indent = indent
                parsed["model_name"] = key
            elif active_model is not None and model_indent is not None:
                if indent <= model_indent:
                    # Reached a sibling model entry; keep parsing the first model only
                    active_model = None
                    model_indent = None
                    continue
                if val_clean:
                    parsed[key] = _parse_yaml_scalar(raw_val)

    return parsed


def update_radiance_yaml(content: str, updates: dict[str, Any]) -> str:
    """Update Radiance YAML keys in place (supports flat YAML and nested `models.<name>`)."""
    if not updates:
        return content

    lines = content.splitlines()
    # Locate the first nested model block under `models:` if present
    in_models = False
    model_header_idx: int | None = None
    model_header_indent: int | None = None
    model_block_end: int | None = None
    child_indent_str = "    "

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _INDENTED_KV_RE.match(raw_line)
        if not match:
            continue
        indent_str, key, raw_val = match.group(1), match.group(2), match.group(3)
        indent = len(indent_str)
        val_clean = _strip_inline_comment(raw_val)

        if indent == 0:
            if model_header_idx is not None:
                model_block_end = idx
                break
            in_models = (key == "models" and not val_clean)
            continue

        if in_models:
            if model_header_idx is None and not val_clean:
                model_header_idx = idx
                model_header_indent = indent
                child_indent_str = indent_str + "  "
            elif model_header_idx is not None and model_header_indent is not None:
                if indent <= model_header_indent:
                    model_block_end = idx
                    break
                child_indent_str = indent_str

    remaining = dict(updates)
    out_lines: list[str] = []

    if model_header_idx is not None:
        end_idx = model_block_end if model_block_end is not None else len(lines)
        for idx, raw_line in enumerate(lines):
            if idx == end_idx and remaining:
                for key, val in remaining.items():
                    out_lines.append(f"{child_indent_str}{key}: {_format_yaml_scalar(val)}")
                remaining.clear()
            if model_header_idx < idx < end_idx:
                match = _INDENTED_KV_RE.match(raw_line)
                if match and match.group(2) in remaining and len(match.group(1)) > (model_header_indent or 0):
                    key = match.group(2)
                    val = remaining.pop(key)
                    out_lines.append(f"{match.group(1)}{key}: {_format_yaml_scalar(val)}")
                    continue
            out_lines.append(raw_line)
        if remaining:
            for key, val in remaining.items():
                out_lines.append(f"{child_indent_str}{key}: {_format_yaml_scalar(val)}")
        return "\n".join(out_lines) + "\n"

    for raw_line in lines:
        if raw_line and not raw_line[0].isspace():
            match = _TOP_LEVEL_KV_RE.match(raw_line)
            if match and match.group(1) in remaining:
                key = match.group(1)
                val = remaining.pop(key)
                out_lines.append(f"{key}: {_format_yaml_scalar(val)}")
                continue
        out_lines.append(raw_line)

    for key, val in remaining.items():
        out_lines.append(f"{key}: {_format_yaml_scalar(val)}")

    return "\n".join(out_lines) + "\n"


def inspect_radiance_service(unit: str = RADIANCE_SERVICE_UNIT) -> dict[str, Any]:
    """Inspect enabled and active state of radiance.service."""
    rc_en, out_en, err_en = _run_cmd(["systemctl", "is-enabled", unit], timeout=10.0)
    rc_ac, out_ac, err_ac = _run_cmd(["systemctl", "is-active", unit], timeout=10.0)
    enabled_state = out_en or err_en or ("unknown" if rc_en != 0 else "enabled")
    active_state = out_ac or err_ac or ("unknown" if rc_ac != 0 else "active")
    return {
        "unit": unit,
        "enabled": rc_en == 0 and enabled_state == "enabled",
        "active": rc_ac == 0 and active_state == "active",
        "enabled_state": enabled_state,
        "active_state": active_state,
    }


def inspect_radiance(
    config_path: Path = DEFAULT_RADIANCE_CONFIG_PATH,
    binary_path: Path = DEFAULT_RADIANCE_BINARY,
    unit: str = RADIANCE_SERVICE_UNIT,
) -> dict[str, Any]:
    """Inspect Radiance binary availability, YAML config, and systemd unit status."""
    config_exists = config_path.is_file()
    raw_yaml = ""
    parsed: dict[str, Any] = {}
    all_models: dict[str, Any] = {}
    if config_exists:
        raw_yaml = config_path.read_text(encoding="utf-8", errors="replace")
        parsed = parse_radiance_yaml(raw_yaml)
        all_models = parse_radiance_yaml_all_models(raw_yaml).get("models", {})

    return {
        "schema_version": 1,
        "installed": binary_path.is_file(),
        "binary_path": str(binary_path),
        "config_path": str(config_path),
        "config_exists": config_exists,
        "config": parsed,
        "models": list(all_models.keys()),
        "has_sibling_models": len(all_models) > 1,
        "raw_yaml": raw_yaml,
        "service": inspect_radiance_service(unit=unit),
    }


def validate_radiance_config(
    yaml_content: str,
    binary_path: Path = DEFAULT_RADIANCE_BINARY,
) -> dict[str, Any]:
    """Validate Radiance YAML statically and via `radiance --config <tmp> --check` if installed."""
    if not yaml_content or not yaml_content.strip():
        return {
            "valid": False,
            "checked_with_binary": False,
            "error": "YAML configuration is empty",
        }

    parsed = parse_radiance_yaml(yaml_content)
    if not parsed:
        return {
            "valid": False,
            "checked_with_binary": False,
            "error": "No valid top-level YAML key/value entries found",
        }

    kv_dtype = parsed.get("kv-cache-dtype")
    if kv_dtype is not None and str(kv_dtype) not in VALID_KV_CACHE_DTYPES:
        return {
            "valid": False,
            "checked_with_binary": False,
            "error": f"Invalid kv-cache-dtype {kv_dtype!r}; expected one of {', '.join(VALID_KV_CACHE_DTYPES)}",
        }

    for int_field in ("max-num-seqs", "max-model-len", "tp"):
        if int_field in parsed:
            val = parsed[int_field]
            if isinstance(val, bool) or not isinstance(val, int) or val < 1:
                return {
                    "valid": False,
                    "checked_with_binary": False,
                    "error": f"Field '{int_field}' must be a positive integer",
                }

    if not binary_path.is_file():
        return {
            "valid": True,
            "checked_with_binary": False,
            "detail": "radiance binary not installed; static YAML validation passed",
        }

    fd, tmp_name = tempfile.mkstemp(prefix="radiance-check-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(yaml_content)
        rc, out, err = _run_cmd([str(binary_path), "--config", tmp_name, "--check"], timeout=30.0)
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass

    return {
        "valid": rc == 0,
        "checked_with_binary": True,
        "returncode": rc,
        "stdout": out,
        "stderr": err,
        **({"error": err or out or f"radiance --check exited with code {rc}"} if rc != 0 else {}),
    }


def control_radiance_service(
    action: str,
    dry_run: bool = False,
    unit: str = RADIANCE_SERVICE_UNIT,
) -> dict[str, Any]:
    """Run start/stop/restart/enable/disable on radiance.service."""
    if action not in VALID_SERVICE_ACTIONS:
        raise ValueError(f"Invalid action {action!r}; expected one of {', '.join(VALID_SERVICE_ACTIONS)}")

    cmd = ["systemctl", action, unit]
    if dry_run:
        return {
            "unit": unit,
            "action": action,
            "dry_run": True,
            "command": cmd,
        }

    rc, out, err = _run_cmd(cmd, timeout=60.0)
    if rc != 0:
        raise RuntimeError(f"systemctl {action} {unit} failed: {err or out}")

    return {
        "unit": unit,
        "action": action,
        "dry_run": False,
        "command": cmd,
        "service": inspect_radiance_service(unit=unit),
    }


def configure_radiance(
    kv_cache_dtype: str | None = None,
    max_num_seqs: int | None = None,
    max_model_len: int | None = None,
    tp: int | None = None,
    raw_yaml: str | None = None,
    restart: bool = True,
    dry_run: bool = False,
    config_path: Path = DEFAULT_RADIANCE_CONFIG_PATH,
    binary_path: Path = DEFAULT_RADIANCE_BINARY,
    unit: str = RADIANCE_SERVICE_UNIT,
) -> dict[str, Any]:
    """Validate and update Radiance YAML configuration, optionally restarting radiance.service."""
    if raw_yaml is not None:
        if not isinstance(raw_yaml, str):
            raise ValueError("raw_yaml must be a string")
        new_yaml = raw_yaml if raw_yaml.endswith("\n") else raw_yaml + "\n"
    else:
        updates: dict[str, Any] = {}
        if kv_cache_dtype is not None:
            if kv_cache_dtype not in VALID_KV_CACHE_DTYPES:
                raise ValueError(
                    f"Invalid kv_cache_dtype {kv_cache_dtype!r}; expected one of {', '.join(VALID_KV_CACHE_DTYPES)}"
                )
            updates["kv-cache-dtype"] = kv_cache_dtype
        if max_num_seqs is not None:
            if isinstance(max_num_seqs, bool) or int(max_num_seqs) < 1:
                raise ValueError("max_num_seqs must be a positive integer")
            updates["max-num-seqs"] = int(max_num_seqs)
        if max_model_len is not None:
            if isinstance(max_model_len, bool) or int(max_model_len) < 1:
                raise ValueError("max_model_len must be a positive integer")
            updates["max-model-len"] = int(max_model_len)
        if tp is not None:
            if isinstance(tp, bool) or int(tp) < 1:
                raise ValueError("tp must be a positive integer")
            updates["tp"] = int(tp)

        if not updates:
            raise ValueError("No configuration changes provided")

        existing = config_path.read_text(encoding="utf-8", errors="replace") if config_path.is_file() else ""
        new_yaml = update_radiance_yaml(existing, updates)

    validation = validate_radiance_config(new_yaml, binary_path=binary_path)
    if not validation.get("valid", False):
        raise ValueError(validation.get("error", "Radiance configuration validation failed"))

    parsed = parse_radiance_yaml(new_yaml)
    if dry_run:
        return {
            "dry_run": True,
            "config_path": str(config_path),
            "config": parsed,
            "raw_yaml": new_yaml,
            "validation": validation,
            "would_restart": restart,
        }

    config_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".radiance-", suffix=".tmp", dir=str(config_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(new_yaml)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, config_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    service_result: dict[str, Any] | None = None
    if restart:
        service_result = control_radiance_service("restart", dry_run=False, unit=unit)

    return {
        "dry_run": False,
        "config_path": str(config_path),
        "config": parsed,
        "raw_yaml": new_yaml,
        "validation": validation,
        "restarted": restart,
        "service": service_result,
    }
