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


def summarize_samples(
    samples: list[dict[str, Any]],
    max_temp_c: float = 95.0,
) -> dict[str, Any]:
    """Aggregate min/mean/max temperatures and power draws and flag thermal excursions."""
    temp_series: dict[str, list[float]] = {}
    power_series: dict[str, list[float]] = {}

    for sample in samples:
        for sensor in sample.get("sensors", []):
            dev_name = sensor.get("name", "unknown")
            for label, val in sensor.get("temps_c", {}).items():
                key = f"{dev_name}.{label}"
                temp_series.setdefault(key, []).append(float(val))
            for label, val in sensor.get("power_w", {}).items():
                key = f"{dev_name}.{label}"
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
    max_samples: int | None = 10,
    max_temp_c: float = 95.0,
    command: list[str] | None = None,
    root: Path = Path("/"),
) -> dict[str, Any]:
    """Sample sensors either for a fixed sample count or for the lifetime of `command`."""
    samples: list[dict[str, Any]] = []
    started = _dt.datetime.now(_dt.timezone.utc).isoformat()
    cmd_rc: int | None = None

    if command:
        proc = subprocess.Popen(command)
        try:
            while True:
                samples.append(take_sample(root=root))
                if proc.poll() is not None:
                    break
                if max_samples is not None and len(samples) >= max_samples:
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
    return {
        "schema_version": 1,
        "tool_version": __version__,
        "started_utc": started,
        "finished_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "interval_s": interval_s,
        "command": command,
        "command_returncode": cmd_rc,
        "summary": summary,
        "samples": samples,
    }
