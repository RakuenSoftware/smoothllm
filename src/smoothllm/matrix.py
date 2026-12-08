"""Generate a published SmoothLLM hardware/runtime support matrix from tuple manifests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from smoothllm.tuples import load_tuple


def _describe_stacks(spec: dict[str, Any]) -> str:
    stacks = spec.get("stacks", {})
    parts: list[str] = []
    rocm = stacks.get("rocm", {})
    if rocm.get("enabled"):
        pkgs = ", ".join(rocm.get("runtime_packages", []))
        parts.append(f"ROCm {rocm.get('minor_release', '')} (`{pkgs}`)")
    cuda = stacks.get("cuda", {})
    if cuda.get("enabled"):
        drv = ", ".join(cuda.get("driver_packages", []))
        tk = ", ".join(cuda.get("toolkit_packages", []))
        parts.append(f"CUDA (`{drv}`, `{tk}`)")
    vk = stacks.get("vulkan", {})
    if vk.get("enabled"):
        parts.append(f"Vulkan/Mesa >= {vk.get('mesa_min_version', '?')} (`{vk.get('source', 'debian')}`)")
    if stacks.get("cpu", {}).get("enabled"):
        parts.append("CPU")
    return "; ".join(parts) or "none"


def render_support_matrix(tuples_dir: Path) -> str:
    """Render a deterministic Markdown support matrix from all tuple JSON files in `tuples_dir`."""
    specs: list[dict[str, Any]] = []
    for path in sorted(tuples_dir.glob("*.json")):
        spec = load_tuple(path)
        spec["_file"] = path.name
        specs.append(spec)

    lines = [
        "# SmoothLLM Hardware & Runtime Support Matrix",
        "",
        "> Generated directly from `tuples/*.json` via `smoothllm-diag matrix`. "
        "Do not claim `qualified` tier until bare-metal boot, compute correctness, and rollback gates pass ([SCOPE](SCOPE.md)).",
        "",
        "| Tuple ID | Milestone | Tier | Checked | OS | Kernel | Reference Hardware | Stacks |",
        "|---|---|---|---|---|---|---|---|",
    ]

    for spec in specs:
        os_info = spec.get("os", {})
        os_str = f"{os_info.get('id', '?')} {os_info.get('version_codename', '?')} ({os_info.get('architecture', '?')})"
        kernel_str = f"`{spec.get('kernel', {}).get('release_pattern', '?')}`"
        hw_devices = ", ".join(spec.get("hardware", {}).get("reference_devices", [])) or "generic"
        stacks_str = _describe_stacks(spec)
        lines.append(
            f"| `{spec['tuple_id']}` | {spec.get('milestone', '?')} | "
            f"**{spec.get('tier', 'experimental')}** | {spec.get('checked_date', '?')} | "
            f"{os_str} | {kernel_str} | {hw_devices} | {stacks_str} |"
        )

    lines.append("")
    lines.append("## Notes")
    lines.append("")
    for spec in specs:
        note = spec.get("notes", "").strip()
        if note:
            lines.append(f"- **`{spec['tuple_id']}`** (`tuples/{spec['_file']}`): {note}")
    lines.append("")
    return "\n".join(lines)
