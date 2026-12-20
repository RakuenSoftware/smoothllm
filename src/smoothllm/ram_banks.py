"""Configurable N-bank host RAM striping and L3/CCX-spread bandwidth planning.

Defaulting to 16 logical RAM banks fits 1, 2, 4, 8, and 16-channel / NUMA
topologies evenly (configurable up to 64, e.g. 48 for 6/12-channel servers).

Controlled bare-metal measurements on .252 (Threadripper 3970X, 8 L3 CCXs,
quad-channel DDR4-3600 = 115.2 GB/s theoretical) established:
- 16 banks + 8 threads (1/CCX) + OMP_PROC_BIND=spread + 1024B NTA prefetch:
  86.06 GB/s median read (86.18 GB/s max), +22.7% over close-packed binding
  (70.13 GB/s) and +2.6 to +3.8 GB/s over the prior 4-way peak (82.2-83.5 GB/s).
- 16 banks + 16 threads + spread non-temporal copy: 87.22 GB/s median.
- Non-divisor thread counts (12T / 24T against 16 banks) suffer straggler
  imbalance (75.4 / 64.0 GB/s), so the planner selects the largest divisor of
  ram_banks at or below the detected L3 CCX count.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

DEFAULT_RAM_BANKS = 16
MIN_RAM_BANKS = 1
MAX_RAM_BANKS = 64
DEFAULT_BANK_ALIGNMENT_BYTES = 2 * 1024 * 1024  # 2 MiB hugepage alignment
DEFAULT_PREFETCH_BYTES = 1024


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _expand_cpulist(raw: str) -> list[int]:
    cpus: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            lo_s, hi_s = token.split("-", 1)
            if lo_s.isdigit() and hi_s.isdigit():
                lo, hi = int(lo_s), int(hi_s)
                if hi >= lo:
                    cpus.extend(range(lo, hi + 1))
        elif token.isdigit():
            cpus.append(int(token))
    return sorted(set(cpus))


def probe_l3_domains(root: Path = Path("/")) -> list[dict[str, Any]]:
    """Discover unique L3 cache (CCX) domains from sysfs cpu*/cache/index3."""
    cpu_dir = root / "sys/devices/system/cpu"
    seen: dict[str, list[int]] = {}
    if cpu_dir.is_dir():
        for entry in sorted(cpu_dir.glob("cpu[0-9]*")):
            suffix = entry.name[3:]
            if not suffix.isdigit():
                continue
            shared = _read_text(entry / "cache/index3/shared_cpu_list")
            if not shared:
                continue
            cpus = _expand_cpulist(shared)
            if not cpus:
                continue
            key = ",".join(str(c) for c in cpus)
            seen.setdefault(key, cpus)

    domains: list[dict[str, Any]] = []
    for idx, cpus in enumerate(sorted(seen.values(), key=lambda c: c[0])):
        domains.append(
            {
                "id": idx,
                "cpus": cpus,
                "cpu_count": len(cpus),
            }
        )
    return domains


def _probe_numa_nodes(root: Path = Path("/")) -> list[int]:
    node_dir = root / "sys/devices/system/node"
    nodes: list[int] = []
    if node_dir.is_dir():
        for entry in sorted(node_dir.glob("node[0-9]*")):
            suffix = entry.name[4:]
            if suffix.isdigit():
                nodes.append(int(suffix))
    return sorted(nodes) or [0]


def validate_ram_banks(ram_banks: int) -> int:
    if isinstance(ram_banks, bool) or not isinstance(ram_banks, int):
        raise ValueError("ram_banks must be an integer")
    if ram_banks < MIN_RAM_BANKS or ram_banks > MAX_RAM_BANKS:
        raise ValueError(
            f"ram_banks must be between {MIN_RAM_BANKS} and {MAX_RAM_BANKS}, got {ram_banks}"
        )
    return ram_banks


def choose_optimal_workers(ram_banks: int, l3_domain_count: int) -> int:
    """Pick the largest divisor of ram_banks <= l3_domain_count (1 worker/CCX) to avoid straggler tails."""
    target = max(1, l3_domain_count)
    divisors = [d for d in range(1, ram_banks + 1) if ram_banks % d == 0]
    under = [d for d in divisors if d <= target]
    if under:
        return under[-1]
    return divisors[0]


def plan_ram_banks(
    total_bytes: int,
    *,
    ram_banks: int = DEFAULT_RAM_BANKS,
    root: Path = Path("/"),
    alignment_bytes: int = DEFAULT_BANK_ALIGNMENT_BYTES,
    prefetch_bytes: int = DEFAULT_PREFETCH_BYTES,
) -> dict[str, Any]:
    """Compute an aligned N-bank host RAM layout and CCD-spread worker policy."""
    nbanks = validate_ram_banks(ram_banks)
    if total_bytes < 0:
        raise ValueError("total_bytes must be non-negative")
    if alignment_bytes <= 0 or (alignment_bytes & (alignment_bytes - 1)) != 0:
        raise ValueError("alignment_bytes must be a positive power of two")

    numa_nodes = _probe_numa_nodes(root)
    l3_domains = probe_l3_domains(root)
    l3_count = len(l3_domains) if l3_domains else len(numa_nodes)

    raw_per_bank = math.ceil(total_bytes / nbanks) if total_bytes > 0 else 0
    if raw_per_bank > 0:
        bank_bytes = (raw_per_bank + alignment_bytes - 1) & ~(alignment_bytes - 1)
    else:
        bank_bytes = 0

    banks: list[dict[str, Any]] = []
    for idx in range(nbanks):
        banks.append(
            {
                "bank_id": idx,
                "numa_node": numa_nodes[idx % len(numa_nodes)],
                "l3_domain": idx % max(1, l3_count),
                "bytes": bank_bytes,
            }
        )

    optimal_workers = choose_optimal_workers(nbanks, l3_count)
    return {
        "ram_banks": nbanks,
        "alignment_bytes": alignment_bytes,
        "requested_total_bytes": total_bytes,
        "allocated_total_bytes": bank_bytes * nbanks,
        "bank_bytes": bank_bytes,
        "numa_nodes": numa_nodes,
        "l3_domain_count": l3_count,
        "recommended_read_workers": optimal_workers,
        "recommended_omp_proc_bind": "spread",
        "recommended_omp_places": "cores",
        "recommended_prefetch_bytes": prefetch_bytes,
        "evenly_divides_numa": (nbanks % len(numa_nodes)) == 0,
        "banks": banks,
    }


def build_ram_bank_env(plan: dict[str, Any]) -> dict[str, str]:
    """Build unit-scoped environment variables for SmoothLLM RAM bank tuning."""
    return {
        "SMOOTHLLM_RAM_BANKS": str(plan["ram_banks"]),
        "SMOOTHLLM_RAM_WORKERS": str(plan["recommended_read_workers"]),
        "SMOOTHLLM_RAM_PREFETCH_BYTES": str(plan["recommended_prefetch_bytes"]),
        "OMP_PROC_BIND": str(plan["recommended_omp_proc_bind"]),
        "OMP_PLACES": str(plan["recommended_omp_places"]),
    }


def resolve_ram_bank_env(
    extra_options: dict[str, Any],
    *,
    total_bytes: int = 0,
    root: Path = Path("/"),
) -> tuple[dict[str, Any] | None, dict[str, str], str | None]:
    """Validate optional `ram_banks` (default 16) and return (plan, env, error_message)."""
    raw = extra_options.get("ram_banks", DEFAULT_RAM_BANKS)
    try:
        nbanks = validate_ram_banks(raw)
    except ValueError as exc:
        return None, {}, str(exc)
    plan = plan_ram_banks(max(0, int(total_bytes)), ram_banks=nbanks, root=root)
    return plan, build_ram_bank_env(plan), None
