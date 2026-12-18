"""Dynamic loader and compute-runtime ABI audit for unmodified inference binaries."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any


def parse_ldd_output(output: str) -> tuple[list[dict[str, str | None]], list[str]]:
    """Parse `ldd` output into (resolved_libs, missing_libs)."""
    resolved: list[dict[str, str | None]] = []
    missing: list[str] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "=> not found" in line:
            soname = line.split("=>", 1)[0].strip()
            missing.append(soname)
            resolved.append({"soname": soname, "path": None})
            continue
        if "=>" in line:
            left, right = line.split("=>", 1)
            soname = left.strip()
            path_part = right.strip().split(" ", 1)[0].strip()
            resolved.append({"soname": soname, "path": path_part or None})
        elif line.startswith("/"):
            path_part = line.split(" ", 1)[0].strip()
            resolved.append({"soname": Path(path_part).name, "path": path_part})
    return resolved, missing


def analyze_compute_runtime_paths(resolved: list[dict[str, str | None]]) -> dict[str, Any]:
    """Detect ROCm, CUDA, and Vulkan runtime linkage and flag mixed generations."""
    rocm_generations: set[str] = set()
    cuda_versions: set[str] = set()
    vulkan_libs: list[str] = []
    issues: list[str] = []

    for entry in resolved:
        soname = entry.get("soname") or ""
        path = entry.get("path") or ""

        # Detect SmoothLLM default ROCm/TheRock (/opt/smoothllm/therock/...)
        if re.search(r"/opt/smoothllm/therock(?:-[^/]+)?/", path):
            rocm_generations.add("therock")
        else:
            # Detect legacy AMD ROCm 10.x (/opt/rocm/core-10.X/...)
            m_core = re.search(r"/opt/rocm/core-(\d+\.\d+)", path)
            if m_core:
                rocm_generations.add(f"amd-rocm-{m_core.group(1)}")
            elif "libamdhip64.so.5" in soname or (
                "/usr/lib/" in path and any(k in soname for k in ("libamdhip64", "librocblas", "libhipblas"))
            ):
                rocm_generations.add("debian-rocm-5.x")

        # Detect CUDA runtime versions (libcudart.so.12 / 13 or /usr/local/cuda-13.5)
        m_cuda_path = re.search(r"/cuda-(\d+\.\d+)", path)
        if m_cuda_path:
            cuda_versions.add(f"cuda-{m_cuda_path.group(1)}")
        elif soname.startswith("libcudart.so."):
            ver = soname[len("libcudart.so.") :].split(".", 1)[0]
            if ver.isdigit():
                cuda_versions.add(f"libcudart-{ver}")

        if "libvulkan.so" in soname:
            vulkan_libs.append(path or soname)

    if len(rocm_generations) > 1:
        issues.append(
            f"mixed ROCm generations on load path: {', '.join(sorted(rocm_generations))}"
        )

    if len(cuda_versions) > 1:
        # Only flag if multiple distinct major versions appear (ignoring path+soname for same major)
        majors = {
            re.search(r"(\d+)", v).group(1)  # type: ignore[union-attr]
            for v in cuda_versions
            if re.search(r"(\d+)", v)
        }
        if len(majors) > 1:
            issues.append(
                f"mixed CUDA major versions on load path: {', '.join(sorted(cuda_versions))}"
            )

    return {
        "rocm_generations": sorted(rocm_generations),
        "cuda_versions": sorted(cuda_versions),
        "vulkan_libs": sorted(set(vulkan_libs)),
        "issues": issues,
    }


def _read_rpaths(binary: Path) -> list[str]:
    if not shutil.which("readelf"):
        return []
    try:
        proc = subprocess.run(
            ["readelf", "-d", str(binary)],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    rpaths: list[str] = []
    for line in proc.stdout.splitlines():
        if "(RPATH)" in line or "(RUNPATH)" in line:
            match = re.search(r"\[([^\]]+)\]", line)
            if match:
                rpaths.append(match.group(1))
    return rpaths


def audit_binary_abi(binary_path: Path) -> dict[str, Any]:
    """Run dynamic loader and compute-runtime ABI audit on an ELF binary."""
    if not binary_path.is_file():
        raise FileNotFoundError(f"Binary not found: {binary_path}")
    if not shutil.which("ldd"):
        raise RuntimeError("ldd not found on this host")

    proc = subprocess.run(
        ["ldd", str(binary_path)],
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ldd failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")

    resolved, missing = parse_ldd_output(proc.stdout)
    runtime_analysis = analyze_compute_runtime_paths(resolved)
    issues = list(runtime_analysis["issues"])
    if missing:
        issues.append(f"missing shared libraries: {', '.join(missing)}")

    return {
        "binary": str(binary_path.resolve()),
        "passed": len(issues) == 0,
        "resolved_count": len(resolved),
        "missing_libraries": missing,
        "rpaths": _read_rpaths(binary_path),
        "rocm_generations": runtime_analysis["rocm_generations"],
        "cuda_versions": runtime_analysis["cuda_versions"],
        "vulkan_libs": runtime_analysis["vulkan_libs"],
        "issues": issues,
    }


def parse_proc_maps(content: str) -> list[dict[str, str | None]]:
    """Extract unique mapped shared-object paths (.so) from /proc/<pid>/maps."""
    seen: set[str] = set()
    resolved: list[dict[str, str | None]] = []
    for line in content.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        path = parts[5].strip()
        if not path.startswith("/"):
            continue
        # Strip trailing " (deleted)" if present
        clean_path = path.split(" (deleted)", 1)[0]
        name = Path(clean_path).name
        if ".so" not in name:
            continue
        if clean_path not in seen:
            seen.add(clean_path)
            resolved.append({"soname": name, "path": clean_path})
    return resolved


def audit_process_maps(pid: int, root: Path = Path("/")) -> dict[str, Any]:
    """Audit live mapped shared libraries for a running process via /proc/<pid>/maps."""
    maps_path = root / "proc" / str(pid) / "maps"
    if not maps_path.is_file():
        raise FileNotFoundError(f"Process maps not readable: {maps_path}")
    content = maps_path.read_text(encoding="utf-8", errors="replace")
    resolved = parse_proc_maps(content)
    runtime_analysis = analyze_compute_runtime_paths(resolved)

    bundled_wheel_libs = [
        e["path"]
        for e in resolved
        if e["path"] and ("site-packages" in e["path"] or ".libs/" in e["path"])
    ]
    hwcaps_libs = [
        e["path"]
        for e in resolved
        if e["path"] and "glibc-hwcaps" in e["path"]
    ]
    issues = list(runtime_analysis["issues"])

    return {
        "pid": pid,
        "passed": len(issues) == 0,
        "mapped_dso_count": len(resolved),
        "rocm_generations": runtime_analysis["rocm_generations"],
        "cuda_versions": runtime_analysis["cuda_versions"],
        "vulkan_libs": runtime_analysis["vulkan_libs"],
        "glibc_hwcaps_libs": sorted(set(hwcaps_libs)),
        "bundled_wheel_libs": sorted(set(bundled_wheel_libs)),
        "issues": issues,
    }
