"""Model file sequential and mmap read benchmark with page-fault accounting.

Implements the non-destructive model-loading measurement protocol from
docs/ACCELERATOR-IO-RESEARCH.md (never writes to /proc/sys/vm/drop_caches).
"""

from __future__ import annotations

import datetime as _dt
import mmap
import resource
import statistics
import time
from pathlib import Path
from typing import Any

from smoothllm import __version__
from smoothllm.topology import probe_topology


def _measure_sequential_read(path: Path, chunk_bytes: int = 4 * 1024 * 1024) -> dict[str, Any]:
    r0 = resource.getrusage(resource.RUSAGE_SELF)
    t0 = time.perf_counter()
    total = 0
    with path.open("rb") as fh:
        while True:
            buf = fh.read(chunk_bytes)
            if not buf:
                break
            total += len(buf)
    elapsed_s = time.perf_counter() - t0
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    mib = total / (1024.0 * 1024.0)
    return {
        "bytes": total,
        "elapsed_s": round(elapsed_s, 4),
        "mib_per_sec": round(mib / elapsed_s, 2) if elapsed_s > 0 else 0.0,
        "minor_faults": r1.ru_minflt - r0.ru_minflt,
        "major_faults": r1.ru_majflt - r0.ru_majflt,
    }


def _measure_mmap_touch(path: Path, page_step: int = 4096) -> dict[str, Any]:
    size = path.stat().st_size
    if size == 0:
        return {
            "bytes": 0,
            "elapsed_s": 0.0,
            "mib_per_sec": 0.0,
            "minor_faults": 0,
            "major_faults": 0,
        }
    r0 = resource.getrusage(resource.RUSAGE_SELF)
    t0 = time.perf_counter()
    acc = 0
    with path.open("rb") as fh:
        with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            for offset in range(0, size, page_step):
                acc ^= mm[offset]
    elapsed_s = time.perf_counter() - t0
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    mib = size / (1024.0 * 1024.0)
    return {
        "bytes": size,
        "elapsed_s": round(elapsed_s, 4),
        "mib_per_sec": round(mib / elapsed_s, 2) if elapsed_s > 0 else 0.0,
        "minor_faults": r1.ru_minflt - r0.ru_minflt,
        "major_faults": r1.ru_majflt - r0.ru_majflt,
        "_checksum_byte": acc,
    }


def run_load_benchmark(
    path: Path,
    mode: str = "both",
    repeats: int = 3,
    order: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Benchmark sequential read and/or mmap page-touching on a model file."""
    if not path.is_file():
        raise FileNotFoundError(f"Model file not found: {path}")
    if mode not in ("read", "mmap", "both"):
        raise ValueError(f"Invalid mode '{mode}' (expected read, mmap, or both)")

    if order is not None:
        active_modes = tuple(order)
    elif mode == "both":
        active_modes = ("read", "mmap")
    else:
        active_modes = (mode,)

    warnings: list[str] = []
    if len(active_modes) > 1:
        warnings.append(
            f"running {active_modes[0]} before {active_modes[1]} warms the OS page cache for "
            f"{active_modes[1]}; compare modes in separate cold/warm runs and note that "
            "'read' transfers every byte while 'mmap' touches 1 byte per 4 KiB page"
        )

    work_labels = {
        "read": "full_sequential_read",
        "mmap": "one_byte_per_4k_page_touch",
    }

    size_bytes = path.stat().st_size
    results: dict[str, Any] = {}

    for active_mode in active_modes:
        fn = _measure_sequential_read if active_mode == "read" else _measure_mmap_touch
        runs = [fn(path) for _ in range(max(1, repeats))]
        speeds = [r["mib_per_sec"] for r in runs]
        results[active_mode] = {
            "work": work_labels.get(active_mode, active_mode),
            "repeats": len(runs),
            "avg_mib_per_sec": round(statistics.mean(speeds), 2),
            "stddev_mib_per_sec": round(statistics.stdev(speeds), 2) if len(speeds) > 1 else 0.0,
            "runs": [
                {k: v for k, v in r.items() if not k.startswith("_")}
                for r in runs
            ],
        }

    return {
        "schema_version": 2,
        "tool_version": __version__,
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "execution_order": list(active_modes),
        "warnings": warnings,
        "file": {
            "path": str(path.resolve()),
            "size_bytes": size_bytes,
        },
        "storage_topology": probe_topology().get("nvme_devices", []),
        "results": results,
    }
