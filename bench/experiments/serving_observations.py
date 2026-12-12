"""Reproduce the performance plan's local controls. No model or live server needed."""

import json
import platform
import shutil
import statistics
import time
from unittest.mock import patch

from smoothllm import serving_bench as serving
from smoothllm import system


def report_timings():
    """Time report construction only. No power actions or changes to the host."""
    run = system._run_cmd

    def skip_vulkan(args, *a, **kw):
        if args[0] == "vulkaninfo":
            return 127, "", ""
        return run(args, *a, **kw)

    def without_vulkan():
        with patch.object(system, "_run_cmd", skip_vulkan):
            return system.collect_system_report()

    def fields():
        return dict(cpu=system.probe_cpu(), gpus=system.probe_gpus(), load=system.probe_load())

    probes = {
        "full": system.collect_system_report,
        "omit_vulkaninfo": without_vulkan,
        "eligibility_fields": fields,
    }
    installed = {cmd: bool(shutil.which(cmd)) for cmd in ("tuned-adm", "dpkg-query", "vulkaninfo")}
    vk_exit = run(["vulkaninfo", "--summary"])[0]
    for probe in probes.values():
        probe()
    samples = {key: [] for key in probes}
    for key in (list(probes) + list(reversed(probes))) * 6:
        start = time.perf_counter_ns()
        probes[key]()
        samples[key].append(round((time.perf_counter_ns() - start) / 1e6, 3))
    return {
        "kernel": platform.release(),
        "cpu": system.probe_cpu()["model_name"],
        "installed": installed,
        "vulkaninfo_exit": vk_exit,
        "samples_ms": samples,
        "median_ms": {key: statistics.median(values) for key, values in samples.items()},
    }


def synthetic_streams():
    """Keep the text and number of chunks fixed. Vary one gap per reply."""
    output = {}
    for gap in (10, 500):
        gaps = [10] * 127 + [gap]
        record = dict(ok=True, ttft_ms=20, itl_ms=gaps, total_ms=20 + sum(gaps), chunk_count=129)
        rows = [record] * 100
        summary = serving.summarize_serving_results(rows, elapsed_s=100 * record["total_ms"] / 1000)
        output[f"last_gap_{gap}_ms"] = {
            "pooled_gap_p99_ms": summary["inter_chunk_latency_ms"]["p99"],
            "max_gap_per_request_p99_ms": summary["max_gap_per_request_ms"]["p99"],
            "request_p99_ms": summary["request_latency_ms"]["p99"],
            "requests_with_gap_over_250_ms": sum(max(r["itl_ms"]) > 250 for r in rows),
        }
    return output


def compare_controls():
    """Give the candidate only the fast replies. Send no network requests."""
    def run(fail_slow):
        rows = []
        for delay in (20, 200) * 50:
            if fail_slow and delay == 200:
                rows.append(dict(ok=False, error="timeout"))
            else:
                rows.append(dict(ok=True, ttft_ms=delay, itl_ms=[10], total_ms=delay + 10, chunk_count=2))
        return {
            "model": "fixture",
            "parameters": dict(max_tokens=2, concurrency=100, requests=100),
            "summary": serving.summarize_serving_results(rows, elapsed_s=1),
        }

    baseline, candidate = run(False), run(True)
    diff = serving.compare_serving_runs(baseline, candidate)
    return {
        "successes": [r["summary"]["requests_ok"] for r in (baseline, candidate)],
        "ttft_p99_ms": diff["ttft_ms"]["p99"],
        "valid_controlled_comparison": diff["valid_controlled_comparison"],
        "warnings": diff["warnings"],
    }


if __name__ == "__main__":
    print(json.dumps({
        "report": report_timings(),
        "synthetic_gaps": synthetic_streams(),
        "synthetic_failures": compare_controls(),
    }, indent=2))
