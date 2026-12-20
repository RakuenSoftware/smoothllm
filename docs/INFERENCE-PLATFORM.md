# Managed inference platform: architecture and product strategy

Status: implemented control plane and engine adapters (`smoothllm 0.2.92+`), with ongoing physical hardware qualification as of 2026-12-20. Software implementation is not a physical qualification claim; see [Support matrix](SUPPORT-MATRIX.md) for per-tuple qualification tiers. See [Roadmap](ROADMAP.md), [Scope](SCOPE.md), [Architecture](ARCHITECTURE.md), [GUI modernization](GUI-DESIGN.md), [Heterogeneous AMD inference](HETEROGENEOUS-AMD.md), [M0 audit](M0-AUDIT.md), and [ADRs](adr/README.md).

## 1. Product decision

SmoothLLM evolves from a qualified bare-metal inference operating environment into a complete local inference appliance, managed through a single web-based SmoothGUI interface. Native compute qualification, signed packages, reversible tuning and independent engine access remain foundational. The new managed layer is a first-class product deliverable, not an optional collection of scripts or a mandatory proxy for independently operated applications.

The accepted engines are:

| Engine | Role | Integration priority |
|---|---|---|
| `llama.cpp` | General-purpose foundation: broad model/quantization compatibility, standard GGUF, CPU and multiple GPU backends, fallback for supported new architectures | P0 |
| `smooth-radiance` | Rakuen's bare-metal AMD Radiance fork (`2.11.0.31`, published in `smoothapt`): fused RDNA3 kernels, native `/v1/native/banks`, `--load-workers`, multi-GPU and heterogeneous AMD inference | P0 |
| `Strata` | Specialized general-purpose acceleration: NVIDIA, MoE, expert streaming, and memory-constrained inference where qualified | P0 |

All three receive first-class native installation, model lifecycle, deployment, scheduling, telemetry, benchmarking and GUI support. In addition, [Aimee](https://github.com/RakuenSoftware/aimee) and `aimee-native` are installed as first-class citizens via signed `AGPL-3.0-only` SmoothAPT packages (`smoothllm-aimee-cli`, `smoothllm-aimee-server`, `smoothllm-aimee-native`), and supported models expose a single default-on **`Enable Aimee Native`** checkbox during install and deployment across all three engines ([ADR-0007](adr/0007-aimee-and-aimee-native-integration.md)). The roles are preferences, not exclusive vendor rules or universal performance claims. Choose automatically only among installed, compatible, qualified engine/device/model combinations; allow explicit operator overrides with validation. Strata's model-specific implementation and GGUF coverage must not be conflated with llama.cpp's broad GGUF support; Radiance's native format and conversion are handled transparently. Verify upstream versions, licensing, model support and native Linux builds when implementing each adapter.

Infernix is dropped. Basalt, TensorRT-LLM, SGLang and other engines are outside the current managed-engine scope. Existing vLLM compute qualification, packages/interfaces where present, user-managed deployments and historical benchmarks are retained; vLLM is not a fourth first-class managed engine under this plan. No removal or regression of existing capabilities is implied. Add engines later only through a documented decision based on model coverage, performance, native Linux operation, supportability and maintenance cost.

## 2. Boundaries and integration with existing code

The management plane owns model artifact preparation, deployment intent, lifecycle, host-level resource scheduling, validation, configuration, policy and observation. Engines own token execution, internal batching, tensor layouts, routing, KV access, actual allocation and inference protocols. SmoothLLM is not writing a fourth inference engine. The scheduler plans and admits deployments; it must not pretend it can control engine-internal token scheduling or enforce universal VRAM quotas. Single-host management is the initial scope; a distributed cluster scheduler, hosted service and mandatory cloud account are not.

```mermaid
flowchart TD
    UI["SmoothGUI: one browser management workspace"] --> A["smoothllm-admin (:8420, unprivileged)"]
    CLI["smoothllm-ctl / automation"] --> A
    A --> M["SQLite WAL state: models, jobs, deployments, schedules, telemetry"]
    M --> HC["smoothllm-hostctl (root UNIX socket, allowlisted host ops)"]
    M --> B["Engine adapters (ram_banks + TheRock + Aimee Native)"]
    B --> L["llama.cpp"]
    B --> R["smooth-radiance"]
    B --> T["Strata"]
    HC --> L
    HC --> R
    HC --> T
    CLIENT["Inference clients / IDEs"] --> G["smoothllm-gateway (:8421, unbuffered) / Direct"]
    G --> AN["aimee-native bridge (default-on for supported models)"]
    AN --> L
    AN --> R
    AN --> T
    L --> RT["Unit-scoped runtimes (ROCm/TheRock, Mesa 26.1.6, CUDA 13.5, N-bank RAM)"]
    R --> RT
    T --> RT
```

Source review at the start of this plan found an existing Python stdlib service in `src/smoothllm/admin_api.py`, CLI in `admin_cli.py`, Radiance configuration/service helper in `radiance.py`, topology, diagnostics, qualification, benchmark, power and wake modules, a versioned OpenAPI document (`docs/ADMIN-API.openapi.json`), a systemd admin service, nginx TLS configuration, and a React/TypeScript frontend in `ui-smoothgui`. Reuse these rather than introducing a competing daemon, second GUI, independent database stack or premature microservices. In particular, extend `smoothllm-admin` as the logical management daemon; only split an isolated worker or gateway process when privilege, workload or measurable fault isolation calls for it. Preserve its loopback binding, current API contracts, headless workflow, static emergency/fallback UI and mutation guard. Keep the existing standard-library-first implementation approach unless a new dependency is justified by an ADR.

The current Radiance helper edits a single configuration/service and its lightweight YAML handling primarily operates on the first model. A multi-deployment implementation must not silently overwrite sibling models or externally managed configurations. Support explicit import/adoption, dry-run, configuration snapshots and backward-compatible migration of the existing Radiance page and power hooks.

The optional managed OpenAI-compatible inference gateway exposes stable model aliases and streaming routes across managed engine instances, with authentication, cancellation, backpressure, bounded queues and observable errors. Route directly or through nginx/streaming proxy where appropriate; do not put the admin API, browser or placement planner in the token path, buffer entire responses, or break direct native endpoints. Preserve wake-on-demand behavior in `smoothllm-wake`: callers should still be able to wake the host and stream after readiness. Other protocols and tool calling are supported only if the selected engine exposes a compatible implementation, not emulated silently.

## 3. Management contract

Use one versioned management API for GUI, CLI and automation; add contracts to the existing OpenAPI schema and typed frontend client. An engine adapter is a small trusted, version-specific implementation of:

- **Capability and health probing:** Detect installed version, binary, runtime ABI/build, GPU architecture capability, and health; publish model architecture, supported formats, quantizations, context limits, cache types, speculative methods, API features, parallel modes, `ram_banks` support, and placement constraints.
- **Metadata and resource planning:** Inspect source tensors and metadata, predict weight and context memory by device, estimate conversion disk space and runtime scratch, prepare artifacts, and report exact effective configuration. Unknown estimates are labeled or conservatively rejected, never fabricated.
- **Validation and unit-scoped rendering:** Validate a deployment intent and propose a placement plan without changing machine state; explain impossible requirements and available alternatives. Convert settings to validated arguments and unit-scoped environment variables (`SMOOTHLLM_RAM_BANKS`, `SMOOTHLLM_RAM_WORKERS`, `OMP_PROC_BIND=spread`, `OMP_PLACES=cores`, and `/opt/smoothllm/therock` paths), preserve supported extension settings, and reject unsupported or out-of-range options explicitly.
- **Lifecycle and telemetry:** Manage per-instance launch, readiness, drain, stop, restart, enable-on-boot, configuration rollback, and health; expose runtime counters and actual allocations; support benchmark execution and cancellation.
- **Qualification honesty:** Distinguish features supported by upstream, present in a specific package build, validated in software/VM, and physically qualified on a hardware/runtime tuple. Cache capability results against version/build/model and invalidate on changes.

Common fields include deployment ID/model revision and artifact ID, engine and version, weight and KV precision, maximum tokens per sequence and concurrent sequences (not ambiguous total contexts), CPU/RAM policy, device IDs and placement/parallelism preferences, endpoint/alias, priority, queue policy, auto-start, schedule, power behavior and backend-specific options. Advanced configuration and an effective native config preview are first-class GUI features. No silent approximation of requested context length, quantization or device choice.

Use durable state (initially evaluate stdlib SQLite, schema migrations and transactions) for models, artifacts, deployment intents, revisions, reservations, operations, schedules, capability records, benchmarks and events. Keep desired state separate from observed systemd/process/engine state. A restart reloads persisted intents, reconciles running or orphaned processes, and never starts duplicates or assumes stale reservations are free. Use stable PCI BDFs and vendor UUIDs where available rather than transient device numbers. A deployment has a state machine such as draft/validated/queued/preparing/starting/ready/draining/stopped/failed; operations have independent persisted IDs and states. Idempotent operations, cancellation, retries, timeout handling, partial failure cleanup and log redaction are mandatory.

## 4. Native packages and runtime matrix

All three engines are prebuilt, signed, versioned and installable via SmoothAPT in the existing smoothllm suite. The GUI installs, upgrades, selects supported versions and rolls back from verified packages. Do not require Docker, Kubernetes or pip builds on the target appliance. Preserve optional user-managed containers and unmanaged applications. Engines are installable on demand or recommended in a flavor/metapackage, not mandatory dependencies of the minimal qualified OS.

Suggested package boundaries (names subject to packaging review):

| Package/group | Responsibility |
|---|---|
| smoothllm-tools / existing admin service | Core host/management APIs and CLI |
| smoothllm-inference | Managed deployment, worker/gateway and configuration components if split needed |
| smoothllm-backend-llamacpp | Pinned upstream builds (CPU, CUDA, HIP, Vulkan where qualified) |
| smoothllm-backend-radiance | Native Radiance server, converters and tooling |
| smoothllm-backend-strata | Native Strata server, model import/preparation and tooling |
| Architecture kernel/runtime packages | Radiance plugins and other build-specific GPU code objects, matched dependency manifests |
| Existing UI package | Compiled shared SmoothGUI web bundle |
| smoothllm-benchmarks (if warranted) | Reuse existing benchmark harness and extend managed workload tests |

Pin source commit, toolchain, flags, architecture targets, dependency closure and licenses; publish build provenance, checksums, signed artifacts, package SBOM/NOTICE as appropriate and compatibility records. Track upstream and submit generally useful fixes upstream; fork only where a specific technical limitation requires a maintained patchset. Keep legacy GPU support separate from claims about unmodified engine/OS performance. Review redistribution of CUDA/ROCm components, model weights, converters and third-party kernels before redistributing. Isolate engine-specific incompatible dependencies at process/package level instead of global environment overrides.

TheRock (`/opt/smoothllm/therock`, tracked in `tuples/0.5-amd-therock.json`) is the default AMD ROCm runtime across RDNA3 (`gfx1100`) and Vega 20 (`gfx906`/MI50), scoped per engine unit via `LD_LIBRARY_PATH` and `ROCM_PATH`. Legacy ROCm 10.2 (`tuples/0.1-gfx1100.json`) remains available as a qualified baseline. Never spoof GPU architecture (`HSA_OVERRIDE_GFX_VERSION`) or ship unsupported instructions. Preserve SmoothKernel qualification, cross-flavor kernel safeguards, APT pinning, secure boot/signing, and LKG recovery. Stable, testing, and experimental are qualification stages; upgrades must stay reversible across engine, runtime, config, and prepared artifacts.

## 5. Model and artifact lifecycle

A single GUI-managed model library uses a shared, content-addressed repository with pinned source revision, file hashes, license, tokenizer/template, architecture, provenance, source precision, engine compatibility and local disk footprint. Import existing local files, directories and sharded GGUF without downloading duplicates. Support Hugging Face discovery, explicit download, authenticated gated access, offline import, pause/resume, integrity verification and safe staging/atomic promotion. Store credentials outside logs and artifacts; do not send prompts/models/telemetry externally by default.

Use GGUF as a preferred interchange format where compatible, not a mandatory conversion of safetensors or native formats. llama.cpp loads supported GGUF directly. Radiance preparation produces engine-native RAD artifacts where required. Strata may import supported GGUF and/or prepare native packs; verify actual model/build support. Conversion is a managed asynchronous job with projected RAM/disk needs, disk-full handling, progress, cancel, restart and versioned cache key (source hashes, converter version, quantization, target architecture/layout and options). Avoid lossy requantization unless explicitly selected and explained. Cache common source and derived artifacts independently, deduplicate using hashes, reference count in-use artifacts, protect active deployments from deletion, offer reclaim preview and verify license constraints. No manual format conversions or engine-specific external UI required.

## 6. Deployments and scheduling: GUI is authoritative workflow

Every management operation below MUST be available through the single SmoothLLM web GUI as well as the management API. The CLI is an alternative, not a prerequisite. See [GUI design](GUI-DESIGN.md) for user flows.

- Create/edit/clone/import and validate deployment profiles. Choose model, automatic/manual engine, precision, context per slot, number of slots, speculative options, device pool, placement strategy, endpoint, startup policy and power limits; show exact planned and observed allocations by device and reason for selection. Provide quality/speed/context/concurrency presets and full explicit overrides.
- Preview a resource plan before accepting it: weights, resident experts/shared trunk, KV and indexer cache, recurrent state, embeddings, draft/MTP weights, kernels/communication/scratch, fragmentation margin, host RAM, staging disk and predicted limits. Never compare a single model size to aggregate VRAM alone.
- Allocate by stable device identity, per-device bytes and engine execution compatibility; handle unequal VRAM and architectures, CPU/GPU placement, NUMA/PCIe topology, P2P, source/derived format, display/unmanaged process reservations and measured free VRAM/RAM. A model's peers and caches must be placed together where necessary. Respect the operator's caps, priority, headroom and no-offload preferences.
- Persist queues, requested schedules (including on-demand, startup and planned time windows where enabled), priorities, mutual-exclusion constraints and reservation leases. Admit only if reliable per-device and host budgets remain; show why a deployment is blocked, what would need to stop, and safe alternatives. Starting, changing or deleting schedules is a visible GUI operation. A schedule uses an explicit timezone; missed events and sleep/wake have a deterministic policy. Prevent duplicate starts and conflicting reservations.
- Run multiple models across one or more engines, possibly simultaneously on a GPU if the engine and measured resource budget permit. Support resident auxiliary models (embeddings, reranking, summarization), dynamic context growth where the engine supports it, graceful eviction after draining, paused/queued states, admission control and configurable priority. Never evict an active request without a declared policy and explicit warning. Initially use cooperative reservations with reconciliation against actual memory and unmanaged processes; no claim of hardware-enforced cross-process VRAM quotas.
- Distinguish host-level deployment scheduling and engine-internal scheduling. SmoothLLM can expose supported batch/queue settings and route requests but the engine executes token-level dispatch. Global rules should not introduce per-token management latency. If two deployments share a device, report contention, throughput/latency changes and revised memory estimates.
- Start/stop/restart/drain, health-check, enable on boot, inspect logs, observe slots/requests/context occupancy, configure aliases/API keys and test endpoints. Recovery actions, failed operations and explicit rollback are available from the UI.
- Integrate with existing `smoothllm-sleepd` and wake proxy: active requests, jobs, queued/imminent scheduled deployments inhibit sleep as required; drain before configured pre-sleep stop, preserve desired state/reservations, reapply power policy and restore appropriate deployments on wake, not every stopped model. Test interrupted starts, downloads, conversion and resumed workloads.

The planner must use native capability contracts, actual tensor metadata, calibrated device measurements and per-device allocation rules. Simple static placement and admission should precede dynamic eviction/migration; a performance-aware automatic engine recommendation should use comparable local benchmarks where available. Always explain assumptions and allow validated overrides.

## 7. Observability, security and operations

- One local event/operation center: persisted job IDs, state/progress/remaining units, cancellation, diagnostics, retry, logs and errors; browser disconnect/reload must not kill work or lose status. Poll or stream incremental updates (SSE/WebSocket justified by measured overhead); do not fan out expensive refreshes on every tab or overwrite unsaved form edits.
- Show actual vs reserved VRAM, host memory, cache occupancy, device/architecture/PCIe topology, temperatures, power, GPU utilization, engine version, deployment state, queue and requests, TTFT/ITL percentiles, per-stream and aggregate throughput, prefill, speculative acceptance and optional energy. Report unavailable counters as unavailable; distinguish allocated capacity from populated context.
- Separate privileged, allowlisted host actions from unprivileged services/model converters. Bind management and internal native endpoints locally by default, TLS through existing nginx, explicit authentication/authorization for all exposed mutations and sensitive reads, preserve mutation disable mode, safe token/key rotation, credential redaction, audit trail and protections for cookie/CSRF/session flows where introduced. Do not expose a passwordless LAN management surface or arbitrary command execution; validate file paths, URLs/downloads, model manifests, argv/config, ports and unit names; sandbox converters where feasible.
- Use constrained systemd units per deployment, resource limits where supported, journal capture, health/restart policy, migration backups, atomic configuration writes and rollback. Preserve operator-managed service configs and the rescue path if the GUI cannot be served.
- No mandatory external telemetry; opt-in diagnostics export redacts secrets and prompts. Keep unattended operations auditable, reversible and interruption-safe. Respect existing system-wide mitigations and prohibit global library/thread overrides, force-probing and overclocking.

## 8. Qualification and benchmarking

Extend existing `smoothllm-bench`, `bench.py`, `load_bench.py`, `serving_bench.py`, topology/monitor and tuple gate rather than starting another benchmark project. OS comparative runs keep upstream engine binaries/flags fixed; engine comparisons are a separate result class. Existing [benchmark methodology](BENCHMARKS.md), [evidence standard](SCOPE.md) and current qualified tuples remain authoritative.

| Measurement | Required dimensions |
|---|---|
| Decode/prefill | Short and long populated context, cold and warm cache; speculative off/on separately |
| Concurrency | 1, 2, 4, 6, 8, 16 where supported; per-session vs wall-clock aggregate; TTFT p50/p95/p99 and inter-token latency |
| Context | 32K, 128K, 256K, 512K, 1M where model allows; record allocated context and actual prompt occupancy |
| Agentic tasks | Repeatable coding/workflow replays including tool round trips, cache reuse, task completion and output quality |
| Memory | Per-device weights/experts, KV, indexer, recurrent and draft states, scratch, host backing; expert cache hit/miss and transfer bytes |
| Hardware | P2P matrices and host DMA, PCIe/NUMA, power limits, thermals, tokens/joule including wall power when measured |
| Reliability | Determinism/correctness, multi-model contention, failure recovery, interruption, sleep/wake, 24-hour soak target |

Record exact model hash, engine commit/package, quantization scheme, format and effective bpw, draft/speculation settings and acceptance, context geometry, driver/kernel tuple, device assignment, batch and arrival model, power/clocks, run repeats and raw results. Match settings for A/B; where formats differ label it a practical comparison rather than attributing gain to kernels alone. Measure current dual-XTX baseline first. Qualify NVIDIA on physical hardware before production claims; LXC/CI only establishes its respective verification tier. No advertised benchmark targets become measured results without evidence.

## 9. Backlog, sequencing and deliverables

See [Roadmap](ROADMAP.md) for managed-platform milestones and dependencies. Keep PRs small and reviewable:

1. Inventory/source audit and ADRs for management boundary, adapter capability contract, persisted state, GUI design alignment and package boundaries.
2. Versioned native package definitions and reproducible builds for all three engines; dependency closure, install/uninstall/rollback and software smoke tests.
3. Shared API/typed client, adapter fixtures, capability and hardware inventory, per-instance process lifecycle and migration of current Radiance service. First end-to-end web-managed deployment for every engine.
4. Model library, safe async jobs and conversion/import/download flow with durable state and reclaimable artifact cache.
5. Admission/reservations/scheduling and multi-model lifecycle, topology-aware placement, GUI workflows and power integrations.
6. Hardware qualification and Radiance heterogeneous development (starts independently at step 1), including single MI50 and mixed-device validation.
7. Benchmark/result UI and measured automatic engine/placement recommendation; compare prefill/decode, quality and workload completion, not just peak tokens/sec.
8. Security, packaging/upgrade/recovery, cross-flavor GUI regression, accessibility and full documentation, then promote tested combinations.

All three accepted engines and the shared GUI/management foundations are P0. Advanced performance-aware scheduling, auto-selection and adaptive optimizations are subsequent P1 enhancements; basic scheduling and deployment management are P0 GUI functionality. Cross-vendor single-model execution is research only; independent AMD/NVIDIA deployments may coexist as capability and testing allow.
