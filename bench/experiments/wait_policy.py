"""Interleave libgomp wait policies for the 8 MiB matrix on eight physical cores."""

import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import tempfile

from weight_reuse import core_groups


def run(binary, cpus, policy):
    env = dict(os.environ, OMP_DYNAMIC="FALSE", OMP_PROC_BIND="close", OMP_NUM_THREADS="8",
               OMP_PLACES=",".join(f"{{{cpu}}}" for cpu in cpus))
    env.pop("GOMP_SPINCOUNT", None)
    env.pop("OMP_WAIT_POLICY", None)
    if policy == "passive":
        env["OMP_WAIT_POLICY"] = "PASSIVE"
    proc = subprocess.run([binary], env=env, capture_output=True, text=True, check=True)
    if proc.stderr:
        raise RuntimeError(proc.stderr)
    times = [float(line.split()[1]) for line in proc.stdout.splitlines()]
    return {"policy": policy, "paired_ms": times, "median_ms": median(times)}


if __name__ == "__main__":
    cpus = [group[0] for group in core_groups()[:8]]
    if len(cpus) < 8:
        raise SystemExit("This comparison needs eight available physical cores")
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(directory) / "weight_reuse"
        source = Path(__file__).with_name("weight_reuse.c")
        flags = ["-O3", "-march=native", "-fopenmp", "-Wall", "-Wextra", "-DMATRIX_ROWS=512"]
        subprocess.run(["gcc", *flags, source, "-o", binary], check=True)
        order = ["default", "passive", "passive", "default"] * 4
        print(json.dumps({
            "kernel": platform.release(),
            "gcc": subprocess.check_output(["gcc", "-dumpfullversion"], text=True).strip(),
            "flags": flags, "cpus": cpus,
            "runs": [run(binary, cpus, policy) for policy in order],
        }, indent=2))
