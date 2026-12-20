# ADR-0004: Single-Host Scheduling, Resource Planning, and Sleep/Wake Integration

- **Status:** Accepted (2026-12-17, M0)
- **Deciders:** SmoothLLM Platform Engineering
- **Related:** [INFERENCE-PLATFORM.md](../INFERENCE-PLATFORM.md), [POWER-MANAGEMENT.md](../POWER-MANAGEMENT.md), [ADR-0001](0001-management-daemon-state-and-auth.md), [ADR-0002](0002-engine-adapter-capability-contract.md), [ADR-0007](0007-aimee-and-aimee-native-integration.md)

## Context

SmoothLLM appliances frequently run multiple workloads on one bare-metal host: a primary coding/agentic model across multiple GPUs, auxiliary embedding/reranking models (including Aimee's `bekko-a25m` embedder), optional `aimee-native` prefix/checkpoint caches, and periodic downloads, conversions, or benchmarks. At the same time, SmoothLLM already ships idle S3 auto-sleep (`smoothllm-sleepd.service`), Wake-on-Demand (`smoothllm-wake-proxy.service`), and AMD GPU DPM profiles (`compute_auto` / `layer_split_high`).

A naive scheduler that compares total model size to aggregate VRAM or kills active inference streams on power transitions will cause OOM crashes, hung AMDKFD AQL queues during S3 suspend, and lost work.

## Decision

### 1. Cooperative Per-Device Resource Planner and Admission Control

- **Stable device identity:** Track every physical GPU and host NUMA node by PCI BDF (`0000:c3:00.0`) and vendor UUID where available, never transient enumeration indices (`GPU 0`).
- **Explicit per-device byte accounting:** Admission control evaluates each target device independently (`device_free_bytes - unmanaged_observed_bytes - existing_reservations - overhead_reserve >= planned_device_bytes`), summing:
  - Main weights / shared trunk and resident routed experts
  - Per-slot KV cache (`max_tokens_per_seq * max_num_seqs`) and sparse attention indexer cache
  - Recurrent/DeltaNet state (e.g., Qwen3.8/Qwen4 GDN layers) and MTP/draft weights
  - `aimee-native` overhead when enabled (Radiance `prefix-cache-mib` + `checkpoint-slots`, `llama.cpp` slot snapshot disk budget under `/var/lib/smoothllm/aimee-native/slots/`)
  - Per-device runtime/communication/prefill scratch and fragmentation margin (targeting `<= 1 GiB/GPU` baseline overhead, reporting actual measured excess rather than hiding it)
  - Host RAM (PLE embeddings, CPU-offloaded layers, cold caches) and staging disk space for conversions
- **Honesty about isolation:** Reservations are **cooperative host-level leases** reconciled continuously against observed `/sys/class/drm` / `rocm-smi` / `nvidia-smi` allocations and unmanaged processes. SmoothLLM does not claim hardware-enforced cross-process VRAM quotas.
- **No silent oversubscription or degradation:** If a deployment cannot fit on its target device pool, admission returns a structured conflict report identifying the bottleneck device(s), blocking deployment(s), and explicit alternatives (e.g., draining a lower-priority deployment, reducing slots, or enabling an explicit offload tier).

### 2. Deployment Lifecycle, Queues, Priorities, and Schedules

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> validated: dry_run pass
    validated --> queued: blocked by reservation
    validated --> preparing: admitted
    queued --> preparing: slot freed
    preparing --> starting: artifacts ready
    starting --> ready: health probe pass
    starting --> failed: startup error
    ready --> draining: stop / sleep / preempt
    draining --> stopped: requests drained
    failed --> stopped: reset
    stopped --> [*]
```

- **Explicit state machine:** Every managed deployment follows persisted transitions in SQLite (`draft -> validated -> queued -> preparing -> starting -> ready -> draining -> stopped | failed`), with desired state (`deployments`) separated from observed runtime state (`deployment_runtime`).
- **Two-level scheduling boundary:** SmoothLLM owns host-level admission, startup order, priority queues, mutual-exclusion groups, and time windows. Individual engines own token-level batching and KV page scheduling, keeping `smoothllm-admin` out of the per-token critical path.
- **Deterministic schedules:** Support `manual`, `startup`, `on_demand` (wake/first-request launch), and `window` (recurring/one-time schedule with explicit IANA timezone). Each schedule declares a deterministic missed-event policy (`skip | run_once_if_within_window`) and preemption policy (`never_preempt | drain_lower_priority`, default `never_preempt`). Never kill an active request unless an explicit preemption policy and operator confirmation permit it.
- **Phased complexity:** M2–M4 implement static deterministic placement, cooperative admission, priority queues, graceful drain, and multi-model residency. Dynamic expert migration and benchmark-driven automatic engine selection remain P1 enhancements after basic admission and calibrated benchmarks exist.

### 3. Integration with `smoothllm-sleepd`, `smoothllm-wake`, and GPU DPM

```mermaid
sequenceDiagram
    participant SD as smoothllm-sleepd
    participant AN as smoothllm-aimee-native@*
    participant EN as smoothllm-deploy@*
    participant HW as amdgpu / S3 Suspend
    SD->>AN: Drain and stop bridge first
    SD->>EN: Drain and stop engine (release AMDKFD queues)
    SD->>HW: Arm WoL + systemctl suspend
    HW-->>SD: Wake-on-LAN resume
    SD->>HW: Apply 5 COMPUTE + DPM=auto
    SD->>EN: Start restore_on_wake engines + wait ready
    EN-->>SD: Health probe OK
    SD->>AN: Start bound aimee-native bridge
```

- **Unified sleep inhibition:** Extend `smoothllm-sleepd` (`src/smoothllm/power.py`) to query `smoothllm-admin`'s local health/activity summary (or shared runtime state under `/run/smoothllm/sleep-inhibit.json`) in addition to `watched_tcp_ports`. Sleep is inhibited whenever:
  1. Any active inference request or `aimee-native` bridge request is in flight on watched ports.
  2. Any durable operation (`download`, `convert`, `benchmark`, `package_upgrade`) is in `running` state.
  3. A scheduled deployment window starts within the configured lead margin (default `5 min`).
- **Ordered pre-sleep drain and stop:** Before `systemctl suspend`, `smoothllm-sleepd` initiates graceful drain (bounded by `drain_timeout_s`) and stops managed services in reverse dependency order, **stopping `smoothllm-aimee-native@*.service` (and legacy `aimee-native-radiance.service`) before `smoothllm-deploy@*.service` / `radiance.service`** so `amdgpu`/`amdkfd` release all AQL queues cleanly.
- **Selective post-wake restoration:** On resume (preserving the sub-10 ms AMD `5 COMPUTE` + `DPM=auto` sysfs critical path from [POWER-MANAGEMENT.md](../POWER-MANAGEMENT.md)), `smoothllm-sleepd` restores only deployments whose persisted `wake_policy` is `restore_on_wake` (or that triggered wake via `smoothllm-wake`), starting the inference engine first and its bound `aimee-native` bridge once the upstream engine passes its readiness probe. Deployments explicitly stopped by the operator stay stopped.
- **Crash/reboot reconciliation:** On daemon boot, `smoothllm-admin` reconciles live `systemd` units against `deployments`, clears stale leases, prevents duplicate launches, and surfaces any failed resume in the Operation Center.

## Consequences

- Multi-model workloads (e.g., primary Qwen4 + auxiliary embedder + Aimee Server) can coexist predictably with visible per-device headroom and contention warnings.
- S3 sleep/wake preserves the measured 36 s wake-to-ready profile while eliminating race conditions between active jobs, scheduled windows, and `aimee-native` bridges.
- Operators inspect and control every queue, priority, schedule, drain, and wake policy from SmoothGUI without editing `/etc/smoothllm/power.json` by hand.

## Verification

- Unit tests cover per-device admission math, fragmented aggregate-VRAM rejection, duplicate-start locks, schedule timezone/DST/missed-event evaluation, drain timeout handling, and sleep inhibition state transitions.
- Hardware soak tests on `.252` verify S3 suspend/resume with active `smoothllm-deploy@*` + `smoothllm-aimee-native@*` units, confirming zero wedged AMDKFD queues and selective restoration.
