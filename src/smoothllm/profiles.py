"""Discovery and safe selection of packaged SmoothLLM TuneD profiles."""

from __future__ import annotations

import configparser
import shutil
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_PROFILE_DIRS = (
    Path("/etc/tuned/profiles"),
    Path("/usr/lib/tuned/profiles"),
)


def parse_tuned_conf(path: Path) -> dict[str, Any]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path, encoding="utf-8")
    summary = parser.get("main", "summary", fallback="").strip()
    include = parser.get("main", "include", fallback="").strip()
    sections = {sec: dict(parser.items(sec)) for sec in parser.sections()}
    return {
        "name": path.parent.name,
        "path": str(path),
        "summary": summary,
        "include": include,
        "sections": sections,
    }


def list_profiles(search_dirs: tuple[Path, ...] = DEFAULT_PROFILE_DIRS) -> list[dict[str, Any]]:
    """List SmoothLLM TuneD profiles, respecting /etc/tuned/profiles override precedence."""
    seen: dict[str, dict[str, Any]] = {}
    for base in search_dirs:
        if not base.is_dir():
            continue
        for entry in sorted(base.glob("smoothllm-*")):
            conf = entry / "tuned.conf"
            if conf.is_file() and entry.name not in seen:
                info = parse_tuned_conf(conf)
                info["source_dir"] = str(base)
                seen[entry.name] = info
    return [seen[k] for k in sorted(seen)]


def get_active_profile() -> str | None:
    if not shutil.which("tuned-adm"):
        return None
    try:
        proc = subprocess.run(
            ["tuned-adm", "active"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout.strip()
    if ":" in out:
        return out.split(":", 1)[1].strip()
    return out or None


def select_profile(
    name: str,
    search_dirs: tuple[Path, ...] = DEFAULT_PROFILE_DIRS,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Switch to a packaged SmoothLLM TuneD profile via tuned-adm."""
    available = {p["name"]: p for p in list_profiles(search_dirs=search_dirs)}
    if name not in available:
        raise ValueError(
            f"Unknown SmoothLLM profile '{name}'. Available: {', '.join(sorted(available)) or 'none'}"
        )
    previous = get_active_profile()
    cmd = ["tuned-adm", "profile", name]
    if dry_run:
        return {
            "changed": False,
            "dry_run": True,
            "previous_profile": previous,
            "target_profile": name,
            "command": cmd,
        }
    if not shutil.which("tuned-adm"):
        raise RuntimeError("tuned-adm is not installed on this host")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15.0, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"tuned-adm failed ({proc.returncode}): {proc.stderr.strip()}")
    return {
        "changed": True,
        "dry_run": False,
        "previous_profile": previous,
        "target_profile": name,
        "active_profile": get_active_profile(),
    }
