# Operator and qualification guide

Runbook for inspecting a host, running qualification gates, executing controlled A/B benchmarks, and rolling back to a last-known-good tuple. See [SCOPE.md](SCOPE.md) for the evidence standard and guardrails.

## 1. Inspect hardware and topology

```bash
smoothllm-diag inspect
smoothllm-diag topology
smoothllm-diag recommend
```

`inspect` reports kernel, GPU, runtime, sensor, and guardrail state. `topology` flags PCIe link width or speed downgrades, NUMA layout, and NVMe queues. `recommend` maps detected PCI devices to candidate tuples.

## 2. Run the qualification gate and ABI audit

Run the 18-check release gate against a tuple manifest:

```bash
smoothllm-diag gate /usr/share/smoothllm/tuples/0.1-gfx1100.json \
  --binary /usr/local/bin/llama-cli \
  --binary /usr/local/bin/llama-bench
```

Audit a single binary or live process for missing shared libraries or mixed ROCm/CUDA generations:

```bash
smoothllm-diag abi /usr/local/bin/llama-cli
smoothllm-diag abi --pid "$(pidof vllm)"
```

Run the physical compute smoke test (including 3-repeat greedy determinism):

```bash
./scripts/smoke-test-compute.sh \
  --tuple tuples/0.1-gfx1100.json \
  --model /path/to/model.gguf \
  --llama-cli /usr/local/bin/llama-cli
```

## 3. Record last-known-good snapshots and roll back

```mermaid
flowchart TD
    Pass["Gate 18/18 PASS"] --> Record["sudo smoothllm-diag rollback record"]
    Record --> LKG["/var/lib/smoothllm/snapshots/last-known-good.json"]
    LKG --> Upgrade["Install candidate kernel or runtime"]
    Upgrade --> OneShot["grub-reboot to candidate (one-shot)"]
    OneShot --> Check{"Candidate passes gate?"}
    Check -->|"Yes"| Promote["Promote default + record new LKG"]
    Check -->|"No / Boot failure"| Revert["Reboot returns to LKG + smoothllm-diag rollback plan"]
```

Record a snapshot after a tuple passes on bare metal, then inspect status or generate a non-destructive rollback plan:

```bash
sudo smoothllm-diag rollback record /usr/share/smoothllm/tuples/0.1-gfx1100.json
smoothllm-diag rollback status
smoothllm-diag rollback plan
```

## 4. Run controlled OS A/B benchmarks

Stop active containers and inference servers first so `--require-idle` passes on both runs ([BENCHMARKS.md](BENCHMARKS.md)). Keep the application binary, model file, and flags identical across both boots.

1. **Measure baseline (for example, stock Debian 13):**
   ```bash
   smoothllm-bench suite /usr/share/smoothllm/suites/0.1-baseline.json \
     --model /path/to/model.gguf \
     --llama-bench /usr/local/bin/llama-bench \
     --require-idle \
     -o ./results/debian13-baseline
   ```
2. **Boot candidate (SmoothKernel) and re-run:**
   ```bash
   smoothllm-bench suite /usr/share/smoothllm/suites/0.1-baseline.json \
     --model /path/to/model.gguf \
     --llama-bench /usr/local/bin/llama-bench \
     --require-idle \
     -o ./results/smoothkernel-candidate
   ```
3. **Compare against `2.0σ` run-to-run variance:**
   ```bash
   smoothllm-bench compare-suite \
     ./results/debian13-baseline \
     ./results/smoothkernel-candidate \
     --markdown \
     -o ./results/comparison.md
   ```
4. **Measure first streamed text and gaps between chunks.** The current report labels chunk gaps `inter_token_latency_ms`. Reasoning text counts toward first text, and one chunk can contain multiple tokens. Use this short run as a smoke test. See the [serving measurement plan](PERFORMANCE-PLAN.md#1-make-serving-results-reproducible) before comparing throughput.
   ```bash
   smoothllm-bench serve \
     --url http://127.0.0.1:8000/v1/chat/completions \
     --model qwen4-iq6r \
     --concurrency 8 \
     --requests 24 \
     --max-tokens 128 \
     --output ./results/serve-c8.json
   ```
5. **Monitor sustained thermals and GPU power:**
   ```bash
   smoothllm-bench monitor --interval 1.0 --samples 300 --max-temp-c 95 \
     -o ./results/thermal.json -- \
     /usr/local/bin/llama-bench -m /path/to/model.gguf -p 512 -n 128 -r 20
   ```

## 5. Manage TuneD profiles and the local admin UI

```bash
smoothllm-diag profile list
sudo smoothllm-diag profile select smoothllm-performance --dry-run
```

Start the loopback admin API (`127.0.0.1:8420`, read-only by default):

```bash
smoothllm-admin --ui-dir /usr/share/smoothllm/ui
```

To enable Web GUI mutations (TuneD profiles, static/DHCP network, Radiance YAML and service control, Power/WoL policy), set `SMOOTHLLM_ADMIN_EXTRA_ARGS=--allow-mutations` in `/etc/default/smoothllm-admin`. For token auth:

```bash
SMOOTHLLM_ADMIN_TOKEN="$(openssl rand -hex 24)" \
  smoothllm-admin --ui-dir /usr/share/smoothllm/ui --allow-mutations
```

## 6. Verify APT channels and pins

```bash
sudo /usr/share/smoothllm/scripts/setup-rocm-keyring.sh
smoothllm-diag apt status
smoothllm-diag tuple render-pins tuples/0.1-gfx1100.json
./scripts/verify-apt-closure.sh
```
