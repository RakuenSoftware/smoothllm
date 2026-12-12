"""Lightweight thermal, GPU power, and load telemetry sampler for sustained workloads."""

from __future__ import annotations

import datetime as _dt
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any

from smoothllm import __version__
from smoothllm.system import probe_load, probe_sensors


def take_sample(root: Path = Path("/")) -> dict[str, Any]:
    return {
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "load": probe_load(root=root),
        "sensors": probe_sensors(root=root),
    }


def _sensor_device_prefix(
    sensor: dict[str, Any],
    name_count_in_sample: int,
    name_occurrence_idx: int,
    duplicate_device_names: set[str],
) -> str:
    dev_name = str(sensor.get("name", "unknown"))
    pci_addr = sensor.get("pci_address")
    if pci_addr:
        return f"{dev_name}[{pci_addr}]"
    hwmon_id = sensor.get("device")
    if hwmon_id and (name_count_in_sample > 1 or dev_name in duplicate_device_names):
        return f"{dev_name}[{hwmon_id}]"
    if name_count_in_sample > 1:
        return f"{dev_name}#{name_occurrence_idx}"
    return dev_name


def summarize_samples(
    samples: list[dict[str, Any]],
    max_temp_c: float = 95.0,
) -> dict[str, Any]:
    """Aggregate min/mean/max temperatures and power draws per physical device and flag thermal excursions."""
    temp_series: dict[str, list[float]] = {}
    power_series: dict[str, list[float]] = {}

    # Track driver names that map to multiple distinct hwmon devices across samples
    seen_hwmon_by_name: dict[str, set[str]] = {}
    for sample in samples:
        for sensor in sample.get("sensors", []):
            dev_name = str(sensor.get("name", "unknown"))
            hwmon_id = sensor.get("device")
            if hwmon_id:
                seen_hwmon_by_name.setdefault(dev_name, set()).add(str(hwmon_id))
    duplicate_device_names = {
        name for name, ids in seen_hwmon_by_name.items() if len(ids) > 1
    }

    for sample in samples:
        sensors = sample.get("sensors", [])
        name_totals: dict[str, int] = {}
        for sensor in sensors:
            dev_name = str(sensor.get("name", "unknown"))
            name_totals[dev_name] = name_totals.get(dev_name, 0) + 1

        name_seen: dict[str, int] = {}
        for sensor in sensors:
            dev_name = str(sensor.get("name", "unknown"))
            occ_idx = name_seen.get(dev_name, 0)
            name_seen[dev_name] = occ_idx + 1
            prefix = _sensor_device_prefix(
                sensor,
                name_count_in_sample=name_totals[dev_name],
                name_occurrence_idx=occ_idx,
                duplicate_device_names=duplicate_device_names,
            )
            for label, val in sensor.get("temps_c", {}).items():
                key = f"{prefix}.{label}"
                temp_series.setdefault(key, []).append(float(val))
            for label, val in sensor.get("power_w", {}).items():
                key = f"{prefix}.{label}"
                power_series.setdefault(key, []).append(float(val))

    def _stats(vals: list[float]) -> dict[str, float]:
        return {
            "min": round(min(vals), 2),
            "mean": round(statistics.mean(vals), 2),
            "max": round(max(vals), 2),
        }

    temps_summary = {k: _stats(v) for k, v in sorted(temp_series.items())}
    power_summary = {k: _stats(v) for k, v in sorted(power_series.items())}
    excursions = [
        {"sensor": k, "max_c": stats["max"], "threshold_c": max_temp_c}
        for k, stats in temps_summary.items()
        if stats["max"] > max_temp_c
    ]

    return {
        "sample_count": len(samples),
        "max_temp_threshold_c": max_temp_c,
        "thermal_stable": len(excursions) == 0,
        "thermal_excursions": excursions,
        "temperatures_c": temps_summary,
        "power_w": power_summary,
    }


def run_monitor(
    interval_s: float = 1.0,
    max_samples: int | None = None,
    max_temp_c: float = 95.0,
    command: list[str] | None = None,
    root: Path = Path("/"),
) -> dict[str, Any]:
    """Sample sensors either for a fixed sample count or for the lifetime of `command`."""
    samples: list[dict[str, Any]] = []
    started = _dt.datetime.now(_dt.timezone.utc).isoformat()
    cmd_rc: int | None = None
    sampling_truncated = False

    if command:
        proc = subprocess.Popen(command)
        try:
            while True:
                samples.append(take_sample(root=root))
                if proc.poll() is not None:
                    break
                if max_samples is not None and len(samples) >= max_samples:
                    sampling_truncated = True
                    break
                time.sleep(interval_s)
            cmd_rc = proc.wait()
        finally:
            if proc.poll() is None:
                proc.terminate()
    else:
        count = max_samples if max_samples is not None else 10
        for idx in range(count):
            samples.append(take_sample(root=root))
            if idx + 1 < count:
                time.sleep(interval_s)

    summary = summarize_samples(samples, max_temp_c=max_temp_c)
    last_sample_utc = samples[-1]["timestamp_utc"] if samples else None
    return {
        "schema_version": 2,
        "tool_version": __version__,
        "started_utc": started,
        "last_sample_utc": last_sample_utc,
        "finished_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "sampling_truncated": sampling_truncated,
        "interval_s": interval_s,
        "command": command,
        "command_returncode": cmd_rc,
        "summary": summary,
        "samples": samples,
    }
