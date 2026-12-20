# Operator and qualification guide

Runbook for operating the SmoothLLM managed inference appliance: inspecting hardware and topology, running qualification gates, managing models/deployments/schedules/Aimee via SmoothGUI or `smoothllm-ctl`, executing controlled OS and managed-engine benchmarks, assembling native engine packages, and rolling back safely. See [SCOPE.md](SCOPE.md), [INFERENCE-PLATFORM.md](INFERENCE-PLATFORM.md), and [ADRs](adr/README.md).

## 1. Inspect hardware, inventory, and topology

```bash
smoothllm-diag inspect
smoothllm-diag inventory
smoothllm-diag topology
smoothllm-diag recommend
```

`inspect` reports kernel, GPU, runtime, sensor, and guardrail state. `inventory` emits stable PCI BDF / UUID device identity and measured VRAM/RAM counters (`null` when unavailable). `topology` reports PCIe link width or speed downgrades, NUMA layout, L3 cache domains (CCXs), the default 16-bank host RAM plan (`ram_banks`), and NVMe queues. `recommend` maps detected PCI devices to candidate tuples.

## 2. Run the qualification gate and ABI audit

Run the 18-check release gate against a tuple manifest (default AMD TheRock tuple `0.5-amd-therock.json`, or legacy ROCm 10.2 `0.1-gfx1100.json`):

```bash
smoothllm-diag gate /usr/share/smoothllm/tuples/0.5-amd-therock.json \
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

## 3. Managed inference control plane, gateway, and SmoothGUI (M1–M7)

SmoothLLM separates its management control plane, privileged host helper, and token data plane into three cooperating systemd services ([ADR-0001](adr/0001-management-daemon-state-and-auth.md)):

```mermaid
flowchart LR
    Op["Browser / smoothllm-ctl"] --> NG["nginx TLS (:443)"]
    NG --> AD["smoothllm-admin (:8420, unprivileged + SQLite WAL)"]
    AD -->|"SO_PEERCRED /run/smoothllm/hostctl.sock"| HC["smoothllm-hostctl (root, allowlisted host ops)"]
    Client["OpenAI / Aimee Client"] --> NG
    NG -->|"/v1/ unbuffered"| GW["smoothllm-gateway (:8421, unprivileged)"]
    GW --> AN["aimee-native bridge"]
    AN --> Eng["smooth-radiance / llama.cpp / Strata"]
```

| Service | User | Default Address / Socket | Responsibility |
|---|---|---|---|
| `smoothllm-hostctl.service` | `root` (group `smoothllm-admin`) | `/run/smoothllm/hostctl.sock` (`0660`, `SO_PEERCRED`) | Strictly allowlisted `systemctl`, `tuned-adm`, `ethtool`, `systemd-networkd`, AMD DPM sysfs, `apt-get`, and Aimee mTLS enrollment |
| `smoothllm-admin.service` | `smoothllm-admin` (unprivileged) | `127.0.0.1:8420` | Versioned `/api/v1/*` management API, SQLite WAL state (`/var/lib/smoothllm/state.db`), engine adapters, scheduler, model library, SSE events, SmoothGUI static assets |
| `smoothllm-gateway.service` | `smoothllm-admin` (unprivileged) | `127.0.0.1:8421` (proxied at `https://<host>/v1/`) | Dedicated unbuffered OpenAI-compatible streaming proxy with Bearer token auth, stable model aliases, backpressure (`429`/`503`), and `aimee-native` bridge routing |

### 3.1 Provisioning SmoothGUI browser accounts and API tokens

Create or rotate a SmoothGUI login account (password passed via environment variable or stdin, never logged):

```bash
SMOOTHLLM_INIT_PASS="$(openssl rand -base64 18)" \
  sudo -u smoothllm-admin smoothllm-admin \
  --state-db /var/lib/smoothllm/state.db \
  --create-user admin \
  --password-env SMOOTHLLM_INIT_PASS \
  --must-change-password
```

Browser logins use `HttpOnly; Secure; SameSite=Strict` cookies plus `X-SmoothLLM-CSRF` on mutations (default 30-minute idle timeout). Automation and OpenAI clients use revocable hashed Bearer tokens created in SmoothGUI (`/api-access`) or via `/api/v1/auth/tokens`.

To enable mutating API/GUI actions, ensure `SMOOTHLLM_ADMIN_EXTRA_ARGS=--allow-mutations` is set in `/etc/default/smoothllm-admin` (without it, `smoothllm-admin` fails closed in read-only mode).

### 3.2 Single-pane SmoothGUI & headless `smoothllm-ctl` parity

Every managed workflow is available in SmoothGUI (`https://<host>/`) and via `smoothllm-ctl`:

- **Models (`/models`):** Search Hugging Face Hub (`Discover on Hugging Face`), import local files/directories/sharded GGUFs without copying weights, preview disk space, launch resumable/cancellable async downloads, prepare cached Radiance (`.rad`) or Strata artifacts, and reclaim unreferenced derived artifacts.
- **Deployments (`/deployments`):** Create, edit, clone, and roll back managed deployments across **llama.cpp**, **smooth-radiance**, and **Strata** with one-click presets (`Balanced`, `Quality`, `Speed`, `Long Context`, `High Concurrency`), non-mutating dry-run resource and effective-config diff previews, non-destructive adoption of legacy `/etc/smoothllm/radiance.yaml`, and live redacted journal logs. All three adapters expose `ram_banks` in `extra_options` (default **16**, range **1 to 64**) and emit unit-scoped `SMOOTHLLM_RAM_BANKS`, `SMOOTHLLM_RAM_WORKERS`, `OMP_PROC_BIND=spread`, and `OMP_PLACES=cores`.
- **First-class Aimee & default-on `aimee-native` (`/aimee`):** All 6 canonical models (`gemma4-e2b`, `gemma4-e4b`, `gemma4-12b`, `gemma4-26b`, `qwen3-8-27b`, `qwen4-35b-a3b`) automatically enable **`Enable Aimee Native`** by default across `smooth-radiance` (`serve-radiance`, validated on `.252` with `--limit-tokens 2048`), `llama.cpp` (`serve-llamacpp` + `--slot-save-path`), and Strata (`serve-strata`). Manage local Aimee Server (`:8743` mTLS / `:8443` UI) or enroll against a remote Aimee Server using a single-use invitation without storing any private keys or tokens in SQLite ([ADR-0007](adr/0007-aimee-and-aimee-native-integration.md)).
- **Scheduling & Power (`/scheduling`, `/system/power`):** Per-device PCI BDF VRAM reservations, priority queues, mutual-exclusion groups, IANA-timezone schedule windows, and unified sleep inhibition (`/run/smoothllm/sleep-inhibit.json`) with bounded pre-sleep drain and upstream-readiness-gated post-wake restoration ([ADR-0004](adr/0004-scheduling-resource-planning-and-power.md)).
- **Operation Center:** Persisted across browser reloads with live SSE log streaming (`?stream=1`), cancellation, and one-click retry on failed/cancelled jobs.

Headless CLI examples:

```bash
export SMOOTHLLM_ADMIN_TOKEN="smllm_..."
smoothllm-ctl health
smoothllm-ctl engines
smoothllm-ctl models discover "gemma4 gguf"
smoothllm-ctl models list
smoothllm-ctl deployments list
smoothllm-ctl deployments start dep-primary --queue-if-blocked
smoothllm-ctl schedules reconcile
smoothllm-ctl operations list --active
smoothllm-ctl aimee status
smoothllm-ctl gateway routes
smoothllm-ctl recommend mdl-abc123 --preference throughput
```

### 3.3 Emergency recovery UI (`/fallback/`)

The zero-Node recovery UI is preserved at `/usr/share/smoothllm/ui-fallback` and served by nginx at `https://<host>/fallback/` (or directly via `smoothllm-admin --ui-dir /usr/share/smoothllm/ui-fallback`) for emergency health, network, power/WoL, TuneD reset, and LKG rollback inspection if the main SmoothGUI bundle is unavailable.

## 4. Native engine & Aimee Debian packaging (ADR-0003)

Validate all 6 pinned component manifests (`llamacpp`, `radiance`, `strata`, `aimee`, `aimee-native`, `therock-gfx906`) and inspect deterministic build plans:

```bash
./packaging/build-backends.sh --validate-only
./packaging/compile-backend.sh --component llamacpp --plan-only
./packaging/compile-backend.sh --component aimee-native --plan-only
```

Compile and assemble reproducible `amd64` `.deb` packages (and verify license/NOTICE/SPDX/isolation compliance):

```bash
./packaging/compile-backend.sh --component llamacpp --version 0.5.0 --gpu-backends cpu,vulkan
./packaging/build-backends.sh --verify-debs packaging/out/backends
```

TheRock ROCm builds install under `/opt/smoothllm/therock` via `smoothllm-rocm-therock` without modifying `/opt/rocm` or `/etc/ld.so.conf.d/`, and are the default AMD ROCm runtime (`tuples/0.5-amd-therock.json`). Mixed `gfx1100` + `gfx906` deployments remain tagged `software_verified` until bare-metal MI50 qualification gates pass ([ADR-0006](adr/0006-heterogeneous-amd-radiance-qualification.md)). `smooth-radiance` (`2.11.0.31`) is published directly to `smoothapt` (`public/smoothllm`).

## 5. Record last-known-good snapshots and roll back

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

Engine package upgrades initiated through SmoothGUI (`/engines`) or `/api/v1/engines/{id}/install` automatically snapshot installed Debian versions and deployment config revisions in SQLite so `/api/v1/engines/{id}/rollback` reverts packages and configs atomically.

## 6. Run controlled OS A/B and managed-engine benchmarks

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
4. **Run matched managed-engine benchmarks (`0.5-managed-engines.json`):**
   ```bash
   smoothllm-bench managed \
     --engine radiance \
     --url http://127.0.0.1:8081/v1 \
     --model qwen4-35b-a3b \
     --profile short_ctx_single \
     --hardware-arch gfx1100 \
     -o ./results/managed-radiance.json
   ```
   Or queue and monitor the same profiles directly from SmoothGUI (`/benchmarks`), where measured local runs drive engine recommendations with explicit `measured` vs. `no_measured_data` honesty.
5. **Measure serving latency, verified token throughput, and per-reply gaps (schema v2):** `smoothllm-bench serve` verifies stream completion (`[DONE]` / `finish_reason`), requests `include_usage` for `completion_tokens_per_sec`, separates `first_reasoning_ms` from `first_content_ms`, and reports both pooled `inter_chunk_latency_ms` and per-reply `max_gap_per_request_ms`.
   ```bash
   smoothllm-bench serve \
     --url http://127.0.0.1:8000/v1/chat/completions \
     --model qwen4-unbound-iq6r \
     --prompts-file ./prompts.txt \
     --server-manifest ./server-manifest.json \
     --concurrency 8 \
     --requests 24 \
     --max-tokens 256 \
     --output ./results/serve-c8.json
   ```
6. **Monitor sustained per-GPU thermals and power:** `monitor` tracks each GPU separately by PCI address and samples for the full lifetime of a wrapped command when `--samples` is omitted:
   ```bash
   smoothllm-bench monitor --interval 1.0 --max-temp-c 95 \
     -o ./results/thermal.json -- \
     /usr/local/bin/llama-bench -m /path/to/model.gguf -p 512 -n 128 -r 20
   ```

## 7. Manage TuneD profiles and AMD GPU DPM policy

```bash
smoothllm-diag profile list
sudo smoothllm-diag profile select smoothllm-performance --dry-run
```

For AMD multi-GPU hosts, keep the default `compute_auto` policy for Radiance (`tp=2`) and `llama.cpp` HIP. For `llama.cpp` Vulkan (RADV) layer-split workloads, opt into `layer_split_high` (+59% decode on dual RX 7900 XTX) and restore afterward:

```bash
smoothllm-power dpm-policy status
sudo smoothllm-power dpm-policy layer_split_high
sudo smoothllm-power dpm-policy restore
```

For models that fit on a single 24 GiB GPU, prefer running **one replica per card** for multi-user serving (lowest tail latency and highest on-time req/s); reserve `tp=2` for models >24 GiB or single-user latency priority.

## 8. Verify APT channels and pins

```bash
sudo /usr/share/smoothllm/scripts/setup-rocm-keyring.sh
smoothllm-diag apt status
smoothllm-diag tuple render-pins tuples/0.1-gfx1100.json
./scripts/verify-apt-closure.sh
```
