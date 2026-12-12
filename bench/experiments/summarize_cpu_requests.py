"""Check the two-request experiment and report pair medians by placement."""

from collections import defaultdict
import csv
from statistics import median
import sys


def stagger(pairs):
    groups = defaultdict(list)
    if set(pairs) != {(block, trial) for block in range(6) for trial in range(16)}:
        raise ValueError("Incomplete stagger sweep")
    for rows in pairs.values():
        a, b = sorted(rows, key=lambda row: float(row["start_ms"]))
        if a["delay_ms"] != b["delay_ms"] or a["prompt"] == b["prompt"]:
            raise ValueError("Mismatched pair")
        start = float(b["start_ms"])
        first, second = float(a["finish_ms"]), float(b["finish_ms"])
        groups[int(a["delay_ms"])].append((start, first, second - start, max(first, second)))
    print("delay  actual_ms  first_ms  second_ms   both_ms  overlaps")
    for delay, values in sorted(groups.items()):
        if len(values) != 12:
            raise ValueError("Incomplete delay group")
        medians = (f"{median(col):9.2f}" for col in zip(*values))
        print(f"{delay:5}", *medians, sum(v[0] < v[1] for v in values))


def summarize(path):
    groups = defaultdict(list)
    hashes = defaultdict(set)
    pairs = defaultdict(list)
    with open(path, newline="") as stream:
        for row in csv.DictReader(stream):
            pairs[int(row["block"]), int(row["trial"])].append(row)
            hashes[row["prompt"]].add(row["output_sha256"])
    if set(hashes) != {"0", "1"} or any(len(values) != 1 for values in hashes.values()):
        raise ValueError(f"{path}: inconsistent replies for the same prompt")
    if "delay_ms" in next(iter(pairs.values()))[0]:
        stagger(pairs)
        return
    if set(pairs) != {(block, trial) for block in range(16) for trial in range(12)}:
        raise ValueError(f"{path}: incomplete run")
    for (block, trial), rows in pairs.items():
        if len(rows) != 2 or {row["prompt"] for row in rows} != {"0", "1"}:
            raise ValueError(f"{block}/{trial}: expected one reply per prompt")
        a, b = rows
        keys = {(r["cpus"], r["batch_threads"], r["mode"]) for r in rows}
        if len(keys) != 1:
            raise ValueError(f"{block}/{trial}: mixed settings")
        cpus, threads, mode = keys.pop()
        first, last = sorted(float(r["finish_ms"]) for r in rows)
        second_start = max(float(r["start_ms"]) for r in rows)
        if mode == "concurrent" and (a["slot"] == b["slot"] or second_start >= first):
            raise ValueError(f"{block}/{trial}: no two-slot overlap")
        if mode == "serial" and second_start < first:
            raise ValueError(f"{block}/{trial}: serial requests overlap")
        groups[len(cpus.split(",")), int(threads), mode].append((first, last, second_start))
    print(path)
    print("cores batch mode          n   first_ms   last_ms   second_start_ms")
    for (cores, threads, mode), samples in sorted(groups.items()):
        if len(samples) != 24:
            raise ValueError(f"Unexpected pair count for {cores}/{threads}/{mode}")
        first, last, start = map(median, zip(*samples))
        print(f"{cores:5} {threads:5} {mode:11} {len(samples):3} {first:10.2f} {last:9.2f} {start:17.2f}")


if __name__ == "__main__":
    for filename in sys.argv[1:]:
        summarize(filename)
