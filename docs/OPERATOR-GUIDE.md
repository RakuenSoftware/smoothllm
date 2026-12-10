# SmoothLLM Operator & Qualification Guide

Practical runbook for inspecting a host, verifying a candidate tuple, running controlled A/B benchmarks, and rolling back safely. See [SCOPE](SCOPE.md) for the evidence standard and safety guardrails.

## 1. Hardware & Topology Inspection

```bash
# Full system, kernel, GPU, runtime, sensor, and guardrail summary
smoothllm-diag inspect

# PCIe link health (detects width/speed downgrades), NUMA locality, and NVMe queues
smoothllm-diag topology

# Recommend candidate tuple(s) for detected PCI devices
smoothllm-diag recommend
```

## 2. Qualification Gate & ABI Audit

Run the unified release qualification gate against a candidate tuple manifest (checks OS/kernel/packages/guardrails, PCIe link health, fallback kernel availability, and optional ELF binary ABI):

```bash
smoothllm-diag gate /usr/share/smoothllm/tuples/0.1-gfx1100.json \
  --binary /usr/local/bin/llama-cli \
  --binary /usr/local/bin/llama-bench
```

To audit a single unmodified `llama.cpp` or `vLLM` binary for missing libraries or mixed ROCm/CUDA generations on its load path:

```bash
smoothllm-diag abi /usr/local/bin/llama-cli
```

To run the full physical compute smoke test (including a 3-repeat greedy determinism check):

```bash
./scripts/smoke-test-compute.sh \
  --tuple tuples/0.1-gfx1100.json \
  --model /path/to/model.gguf \
  --llama-cli /usr/local/bin/llama-cli
```

## 3. Recording Last-Known-Good & Rollback Planning

Once a tuple passes verification on bare metal, record a last-known-good snapshot:

```bash
sudo smoothllm-diag rollback record /usr/share/smoothllm/tuples/0.1-gfx1100.json
```

Inspect installed kernels or generate a non-destructive rollback plan (exact `grub-reboot`, `grub-set-default`, and `apt-get install --allow-downgrades` commands):

```bash
smoothllm-diag rollback status
smoothllm-diag rollback plan
```

## 4. Controlled OS A/B Benchmarks

Per [BENCHMARKS](BENCHMARKS.md) and [ROADMAP](ROADMAP.md), stop active containers/workloads before measuring so the host is idle (`--require-idle` enforces CPU load and GPU VRAM thresholds).

1. **Boot Baseline (e.g., Stock Debian 13 kernel) and run the suite:**
   ```bash
   smoothllm-bench suite /usr/share/smoothllm/suites/0.1-baseline.json \
     --model /path/to/model.gguf \
     --llama-bench /usr/local/bin/llama-bench \
     --require-idle \
     -o ./results/debian13-baseline
   ```
2. **Boot Candidate (SmoothKernel) with the identical binary and model, and re-run:**
   ```bash
   smoothllm-bench suite /usr/share/smoothllm/suites/0.1-baseline.json \
     --model /path/to/model.gguf \
     --llama-bench /usr/local/bin/llama-bench \
     --require-idle \
     -o ./results/smoothkernel-candidate
   ```
3. **Compare against run-to-run variance and publish a Markdown report:**
   ```bash
   smoothllm-bench compare-suite \
     ./results/debian13-baseline \
     ./results/smoothkernel-candidate \
     --markdown \
     -o ./results/comparison.md
   ```
4. **Optional sustained-load thermal & GPU power monitoring:**
   ```bash
   smoothllm-bench monitor --interval 1.0 --samples 300 --max-temp-c 95 \
     -o ./results/thermal.json -- \
     /usr/local/bin/llama-bench -m /path/to/model.gguf -p 512 -n 128 -r 20
   ```

## 5. TuneD Profiles & Local Admin UI

List or switch packaged experimental TuneD profiles:

```bash
smoothllm-diag profile list
sudo smoothllm-diag profile select smoothllm-general --dry-run
```

Start the local-only administration API and browser UI on loopback (`127.0.0.1:8420`, read-only by default):

```bash
smoothllm-admin --ui-dir /usr/share/smoothllm/ui
```

To enable mutations (TuneD profile switching, static/DHCP network configuration, Radiance YAML & service control, and Power/WoL/Idle-Sleep policy editing) via the Web GUI and API, add `SMOOTHLLM_ADMIN_EXTRA_ARGS=--allow-mutations` to `/etc/default/smoothllm-admin` (or pass `--allow-mutations` with an optional bearer token):

```bash
SMOOTHLLM_ADMIN_TOKEN="$(openssl rand -hex 24)" \
  smoothllm-admin --ui-dir /usr/share/smoothllm/ui --allow-mutations
```

## 6. APT Channel & Pin Verification

Install AMD's ROCm Debian 13 signing key and verify APT sources, pins, and referenced keyrings:

```bash
sudo /usr/share/smoothllm/scripts/setup-rocm-keyring.sh
smoothllm-diag apt status
```

Regenerate APT pins directly from any tuple manifest:

```bash
smoothllm-diag tuple render-pins tuples/0.1-gfx1100.json
```

Verify full Debian Trixie + `trixie-backports` + AMD ROCm 10.2 dependency closure non-destructively inside a `debian:trixie` container:

```bash
./scripts/verify-apt-closure.sh
```
