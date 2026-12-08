"""Inspect SmoothLLM APT deb822 sources, pinning files, and referenced GPG keyrings."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _parse_deb822_signed_by(path: Path) -> list[str]:
    keyrings: list[str] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return keyrings
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Signed-By:"):
            val = stripped.split(":", 1)[1].strip()
            if val:
                keyrings.append(val)
    return keyrings


def inspect_apt_config(root: Path = Path("/")) -> dict[str, Any]:
    """Verify SmoothLLM APT sources, pins, and referenced Signed-By keyring files."""
    sources_dir = root / "etc/apt/sources.list.d"
    prefs_dir = root / "etc/apt/preferences.d"

    sources: list[dict[str, Any]] = []
    missing_keyrings: list[str] = []
    if sources_dir.is_dir():
        for src in sorted(sources_dir.glob("smoothllm-*.sources")):
            keyrings = _parse_deb822_signed_by(src)
            keyring_status: list[dict[str, Any]] = []
            for kr in keyrings:
                kr_path = root / kr.lstrip("/")
                exists = kr_path.is_file()
                keyring_status.append({"path": kr, "exists": exists})
                if not exists:
                    missing_keyrings.append(kr)
            sources.append(
                {
                    "file": src.name,
                    "path": str(src),
                    "keyrings": keyring_status,
                }
            )

    pin_files = (
        [p.name for p in sorted(prefs_dir.glob("*smoothllm*.pref"))]
        if prefs_dir.is_dir()
        else []
    )

    issues: list[str] = []
    if not pin_files:
        issues.append("no SmoothLLM APT preferences file found in /etc/apt/preferences.d/")
    for kr in sorted(set(missing_keyrings)):
        issues.append(f"referenced APT keyring missing: {kr}")

    return {
        "schema_version": 1,
        "healthy": len(issues) == 0,
        "sources": sources,
        "pin_files": pin_files,
        "missing_keyrings": sorted(set(missing_keyrings)),
        "issues": issues,
    }
