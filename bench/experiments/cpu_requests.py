"""Measure time to the first and last of two complete llama-server replies on Linux."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from weight_reuse import core_groups


PROMPTS = ("Once upon a time", "One sunny morning")
MODES = ("serial", "concurrent", "concurrent", "serial")


def request(port, index):
    body = json.dumps(dict(prompt=PROMPTS[index], n_predict=64, temperature=0,
                           seed=42, cache_prompt=False, ignore_eos=True))
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        start = time.perf_counter_ns()
        conn.request("POST", "/completion", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read()
        end = time.perf_counter_ns()
    finally:
        conn.close()
    r = json.loads(raw)
    if (response.status != 200 or not r["stop"] or r["truncated"] or not r["content"]
            or r["tokens_predicted"] != 64 or r["timings"]["cache_n"] != 0
            or r["tokens_evaluated"] + 64 > 128):
        raise RuntimeError(f"Unexpected completion for prompt {index}: {r}")
    return start, end, r["id_slot"], r["tokens_evaluated"], sha256(r["content"].encode()).hexdigest()


def measure(pool, port, mode, first, delay_ms=0):
    order = [first, 1 - first]
    if mode == "serial":
        replies = [pool.submit(request, port, i).result() for i in order]
    elif delay_ms:
        first_reply = pool.submit(request, port, first)
        time.sleep(delay_ms / 1000)
        second_reply = pool.submit(request, port, 1 - first)
        replies = [first_reply.result(), second_reply.result()]
    else:
        replies = list(pool.map(lambda i: request(port, i), order))
    origin = min(r[0] for r in replies)
    for i, (start, end, slot, tokens, digest) in sorted(zip(order, replies)):
        yield [i, slot, tokens, (start - origin) / 1e6, (end - origin) / 1e6, digest]


def run(server, model, cpus, tb, pool, writer, block, stagger=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    mask = ",".join(map(str, cpus))
    cmd = ["taskset", "-c", mask, server, "-m", model, "--host", "127.0.0.1",
           "--port", str(port), "-ngl", "0", "-np", "2", "-c", "256", "-t", str(len(cpus)),
           "-tb", str(tb), "--no-webui", "--no-cache-prompt", "-cram", "0"]
    env = dict(os.environ, LD_LIBRARY_PATH=str(server.parent))
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, env=env)
    try:
        for _ in range(150):
            if proc.poll() is not None:
                raise RuntimeError("Server exited during startup")
            conn = HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                conn.request("GET", "/health")
                if conn.getresponse().status == 200:
                    break
            except ConnectionRefusedError:
                pass
            finally:
                conn.close()
            time.sleep(0.05)
        else:
            raise TimeoutError("Server unavailable")
        for mode in ("serial", "concurrent"):
            list(measure(pool, port, mode, 0))
        if stagger:
            delays = [0, 5, 10, 15, 20, 25, 30, 40]
            for trial, delay in enumerate(delays + delays[::-1]):
                for row in measure(pool, port, "concurrent", trial % 2, delay):
                    writer.writerow([block, mask, tb, trial, delay, *row])
        else:
            for trial, mode in enumerate(MODES * 3):
                for row in measure(pool, port, mode, trial % 2):
                    writer.writerow([block, mask, tb, trial, mode, *row])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--stagger", action="store_true", help="Sweep arrival delays on four cores")
    args = parser.parse_args()
    cores = [g[0] for g in core_groups()[:8]]
    if len(cores) < (4 if args.stagger else 8):
        parser.error("Too few physical cores for this sweep")
    cases = [(2, 2), (4, 4), (8, 8), (8, 4)]
    schedule = [(4, 4)] * 6 if args.stagger else (cases + cases[::-1]) * 2
    mode_column = "delay_ms" if args.stagger else "mode"
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["block", "cpus", "batch_threads", "trial", mode_column, "prompt",
                     "slot", "input_tokens", "start_ms", "finish_ms", "output_sha256"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        for block, (count, tb) in enumerate(schedule):
            run(args.server.resolve(), args.model.resolve(), cores[:count], tb, pool, writer, block, args.stagger)
