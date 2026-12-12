"""Run a local FP32 matrix experiment. Only the child workers have affinity set."""

import json
import os
import platform
import subprocess
import tempfile
from pathlib import Path
from statistics import median


def core_groups():
    groups = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        path = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list")
        groups.setdefault(path.read_text().strip(), []).append(cpu)
    return list(groups.values())


def sweep(binary):
    groups = core_groups()[:8]
    cases = {}
    for count in (1, 2, 4, 8):
        if len(groups) < count:
            break
        cases[f"{count}c"] = [group[0] for group in groups[:count]]
        if count >= 4 and all(len(g) >= 2 for g in groups[:count]):
            cases[f"{count}c_smt"] = [cpu for g in groups[:count] for cpu in g[:2]]
    results = {}
    metrics = ["separate_ms", "paired_ms", "one_team_ms"]
    for key in list(cases) + list(reversed(cases)):
        cpus = cases[key]
        env = dict(
            os.environ,
            OMP_NUM_THREADS=str(len(cpus)),
            OMP_DYNAMIC="FALSE",
            OMP_PLACES=",".join(f"{{{cpu}}}" for cpu in cpus),
            OMP_PROC_BIND="close",
        )
        output = subprocess.run([binary], env=env, text=True, capture_output=True, check=True)
        if output.stderr:
            raise RuntimeError(output.stderr)
        samples = results.setdefault(key, {"cpus": cpus, **{name: [] for name in metrics}})
        for row in output.stdout.splitlines():
            for name, value in zip(metrics, row.split(), strict=True):
                samples[name].append(float(value))
    for data in results.values():
        for name in metrics:
            data["median_" + name] = median(data[name])
    return results


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(directory) / "weight_reuse"
        source = Path(__file__).with_suffix(".c")
        flags = ["-O3", "-march=native", "-fopenmp", "-Wall", "-Wextra"]
        cpu = next(
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        )
        results = {
            "kernel": platform.release(),
            "cpu": cpu,
            "gcc": subprocess.check_output(["gcc", "-dumpfullversion"], text=True).strip(),
            "flags": flags,
            "wait_policy": os.getenv("OMP_WAIT_POLICY", "default"),
            "spin_count": os.getenv("GOMP_SPINCOUNT", "default"),
            "sweeps": [],
        }
        # Reverse the order on the second run to expose drift between sizes.
        for rows in (8192, 512, 512, 8192):
            subprocess.run(["gcc", *flags, f"-DMATRIX_ROWS={rows}", source, "-o", binary], check=True)
            results["sweeps"].append({"rows": rows, "cols": 4096, "cases": sweep(binary)})
        print(json.dumps(results, indent=2))
