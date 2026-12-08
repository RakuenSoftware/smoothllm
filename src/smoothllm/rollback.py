"""Kernel boot inspection, last-known-good tuple snapshots, and rollback planning."""

from __future__ import annotations

import datetime as _dt
import json
import platform
import re
from pathlib import Path
from typing import Any

DEFAULT_SNAPSHOT_DIR = Path("/var/lib/smoothllm/snapshots")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def parse_grub_defaults(content: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def parse_grub_menuentries(content: str) -> list[str]:
    entries: list[str] = []
    for match in re.finditer(r"^\s*menuentry\s+['\"]([^'\"]+)['\"]", content, re.MULTILINE):
        entries.append(match.group(1))
    return entries


def inspect_rollback_status(
    root: Path = Path("/"),
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
) -> dict[str, Any]:
    current_release = platform.uname().release
    boot_dir = root / "boot"
    installed_kernels: list[dict[str, Any]] = []
    if boot_dir.is_dir():
        for vmlinuz in sorted(boot_dir.glob("vmlinuz-*")):
            rel = vmlinuz.name[len("vmlinuz-") :]
            installed_kernels.append(
                {
                    "release": rel,
                    "path": str(vmlinuz),
                    "is_current": rel == current_release,
                    "is_smoothkernel": "smoothkernel" in rel,
                    "is_experimental_variant": "-exp-" in rel,
                }
            )

    grub_default_raw = _read_text(root / "etc/default/grub") or ""
    grub_defaults = parse_grub_defaults(grub_default_raw)
    grub_cfg_raw = _read_text(root / "boot/grub/grub.cfg") or ""
    menuentries = parse_grub_menuentries(grub_cfg_raw)

    fallback_candidates = [
        k["release"]
        for k in installed_kernels
        if not k["is_current"] and not k["is_experimental_variant"]
    ]

    lkg = load_last_known_good(snapshot_dir)

    return {
        "current_kernel": current_release,
        "installed_kernels": installed_kernels,
        "fallback_candidates": fallback_candidates,
        "rollback_available": len(fallback_candidates) > 0,
        "grub_default": grub_defaults.get("GRUB_DEFAULT"),
        "grub_menuentry_count": len(menuentries),
        "grub_menuentries": menuentries[:20],
        "last_known_good": {
            "tuple_id": lkg.get("tuple_id"),
            "kernel_release": lkg.get("kernel_release"),
            "recorded_utc": lkg.get("recorded_utc"),
            "verified": lkg.get("verified"),
        }
        if lkg
        else None,
    }


def record_known_good_snapshot(
    report: dict[str, Any],
    tuple_id: str,
    verified: bool,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
) -> dict[str, Any]:
    """Persist a last-known-good kernel and tracked-package snapshot."""
    now = _dt.datetime.now(_dt.timezone.utc)
    snapshot = {
        "schema_version": 1,
        "recorded_utc": now.isoformat(),
        "tuple_id": tuple_id,
        "verified": verified,
        "kernel_release": report.get("kernel", {}).get("release", ""),
        "tuned_active": report.get("runtimes", {}).get("tuned_active"),
        "tracked_packages": dict(report.get("runtimes", {}).get("tracked_packages", {})),
    }
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    history_path = snapshot_dir / f"snapshot-{stamp}.json"
    lkg_path = snapshot_dir / "last-known-good.json"
    payload = json.dumps(snapshot, indent=2) + "\n"
    history_path.write_text(payload, encoding="utf-8")
    lkg_path.write_text(payload, encoding="utf-8")
    snapshot["snapshot_path"] = str(lkg_path)
    return snapshot


def load_last_known_good(snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR) -> dict[str, Any] | None:
    lkg_path = snapshot_dir / "last-known-good.json"
    if not lkg_path.is_file():
        return None
    try:
        data = json.loads(lkg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def diff_tracked_packages(
    current_pkgs: dict[str, str],
    target_pkgs: dict[str, str],
) -> dict[str, Any]:
    changed: list[dict[str, str]] = []
    added_since_lkg: list[str] = []
    removed_since_lkg: list[dict[str, str]] = []

    for pkg, target_ver in sorted(target_pkgs.items()):
        cur_ver = current_pkgs.get(pkg)
        if cur_ver is None:
            removed_since_lkg.append({"package": pkg, "target_version": target_ver})
        elif cur_ver != target_ver:
            changed.append(
                {
                    "package": pkg,
                    "current_version": cur_ver,
                    "target_version": target_ver,
                }
            )
    for pkg in sorted(current_pkgs):
        if pkg not in target_pkgs:
            added_since_lkg.append(pkg)

    return {
        "changed": changed,
        "missing_from_current": removed_since_lkg,
        "extra_in_current": added_since_lkg,
    }


def build_rollback_plan(
    current_report: dict[str, Any],
    rollback_status: dict[str, Any],
    snapshot: dict[str, Any] | None = None,
    target_kernel: str | None = None,
) -> dict[str, Any]:
    """Generate a non-destructive rollback plan for kernel and tracked packages."""
    installed = {k["release"] for k in rollback_status.get("installed_kernels", [])}
    fallbacks = rollback_status.get("fallback_candidates", [])

    chosen_kernel = target_kernel
    if not chosen_kernel and snapshot:
        snap_kernel = snapshot.get("kernel_release")
        if snap_kernel and snap_kernel in installed:
            chosen_kernel = snap_kernel
    if not chosen_kernel and fallbacks:
        chosen_kernel = fallbacks[-1]

    grub_entry: str | None = None
    if chosen_kernel:
        for entry in rollback_status.get("grub_menuentries", []):
            if chosen_kernel in entry and "recovery" not in entry.lower():
                grub_entry = entry
                break

    commands: list[str] = []
    if grub_entry:
        commands.append(f"sudo grub-reboot '{grub_entry}'  # one-time test boot")
        commands.append(f"sudo grub-set-default '{grub_entry}'  # persistent rollback")
    elif chosen_kernel:
        commands.append(
            f"# Select kernel '{chosen_kernel}' from the GRUB menu (no matching grub.cfg entry parsed)"
        )

    pkg_diff = None
    if snapshot:
        cur_pkgs = current_report.get("runtimes", {}).get("tracked_packages", {})
        target_pkgs = snapshot.get("tracked_packages", {})
        pkg_diff = diff_tracked_packages(cur_pkgs, target_pkgs)
        restore_specs = [
            f"{item['package']}={item['target_version']}"
            for item in pkg_diff["changed"] + pkg_diff["missing_from_current"]
        ]
        if restore_specs:
            commands.append(
                "sudo apt-get install --allow-downgrades " + " ".join(restore_specs)
            )

    return {
        "current_kernel": rollback_status.get("current_kernel"),
        "target_kernel": chosen_kernel,
        "target_kernel_installed": bool(chosen_kernel and chosen_kernel in installed),
        "grub_menuentry": grub_entry,
        "snapshot_tuple_id": snapshot.get("tuple_id") if snapshot else None,
        "snapshot_recorded_utc": snapshot.get("recorded_utc") if snapshot else None,
        "package_diff": pkg_diff,
        "commands": commands,
    }
