# ADR-0006: Heterogeneous AMD (`gfx1100` + `gfx906`) Runtime and Radiance Strategy

- **Status:** Accepted (2026-12-17, M0)
- **Deciders:** SmoothLLM Platform Engineering
- **Related:** [HETEROGENEOUS-AMD.md](../HETEROGENEOUS-AMD.md), [M0-AUDIT.md](../M0-AUDIT.md), [ADR-0002](0002-engine-adapter-capability-contract.md), [ADR-0003](0003-native-engine-packaging-and-runtimes.md)

## Context

SmoothLLM's primary AMD reference host (`.252`) runs two RX 7900 XTX GPUs (`gfx1100`, 24 GiB each, RDNA3 wave32) on a qualified ROCm 10.2 tuple (`tuples/0.1-gfx1100.json`), and is adding a first 32 GiB Instinct MI50 (`gfx906`, Vega 20 wave64) for an 80 GiB mixed-architecture target (`Qwen4 35B Q8` with `6 × 512K Q8 KV` slots and `<= 1 GiB/GPU` runtime overhead) before any decision to buy additional MI50 cards.

M0 source and repository inspection ([M0-AUDIT.md §3](../M0-AUDIT.md#3-heterogeneous-amd-gfx1100--gfx906-stack-and-blocker-audit)) verified four critical facts:

1. AMD's live Debian 13 ROCm 10.2 repository (`stable.repo.amd.com/rocm/core/packages/debian13`) ships `gfx1100` and `gfx908/90a/942/950` **but omits `gfx906` entirely**.
2. Upstream `ROCm/TheRock` (`1a6e9b33a756`, `cmake/therock_amdgpu_targets.cmake`) **still defines `gfx906` as a first-class target** (`therock_add_amdgpu_target(gfx906 ...)` excluding only `hipBLASLt`, `hipSPARSELt`, `composable_kernel`, `rocWMMA`, `hipTensor`, `rocprofiler-compute`), meaning core HIP, ROCr, LLVM/clang, rocBLAS, Tensile, and RCCL remain natively buildable for `gfx906` alongside `gfx1100`.
3. Rakuen's maintained fork [`RakuenSoftware/smooth-radiance`](https://github.com/RakuenSoftware/smooth-radiance) (based on Radiance `2.10.1`, pinned at `76680376f483`) includes `libv20/` (20 `.hip` kernels for `gfx906`), `core/place/` (heat-driven expert placement), fused RDNA3 (`libr3d`) paged-attention/MoE kernels, native `/v1/native/banks`, `--load-workers`, and `smoothllm-gfx1100` / `smoothllm-gfx1100-gfx906` CMake presets.
4. Upstream Strata `v0.2.33` explicitly forbids mixing `STRATA_HIP_GFX906` (wave64) and `STRATA_ENABLE_HIP` (wave32) in one build (`engine/CMakeLists.txt:106`), confirming **Radiance** is the sole viable engine for single-instance `gfx1100` + `gfx906` execution.

## Decision

### 1. Default Native TheRock Runtime Package (`smoothllm-rocm-therock` + per-arch targets)

- Adopt `ROCm/TheRock` as SmoothLLM's default native ROCm runtime (`packaging/backends/therock.json`, `tuples/0.5-amd-therock.json`) via a unified base package (`smoothllm-rocm-therock`) and per-architecture target packages (`smoothllm-rocm-therock-{gfx906,gfx1100,gfx1201,gfx1151,gfx1030,gfx90a,gfx942}`) installed strictly under `/opt/smoothllm/therock/`.
- Preserve `tuples/0.1-gfx1100.json` and AMD Debian 13 ROCm 10.2 (`amdrocm-core-sdk10.2-gfx1100`) as a legacy/optional compatibility lane.
- **No architecture spoofing or global overrides:** Prohibit `HSA_OVERRIDE_GFX_VERSION`, global `LD_LIBRARY_PATH`, or `/etc/ld.so.conf.d/` edits. Systemd deployment units set unit-scoped `ROCM_PATH` and `LD_LIBRARY_PATH` / `RPATH` pointing to `/opt/smoothllm/therock`.
- Never attempt to emulate unavailable hardware instructions (e.g., native FP8/BF16 matrix ops absent on `gfx906`); restrict `gfx906` ranks to verified native FP16/FP32/INT8/quantized `libv20` paths and reject unsupported ops explicitly during planning.

### 2. Targeted Radiance Patchset for Mixed-Family Execution (`M5`)

Build on [`RakuenSoftware/smooth-radiance`](https://github.com/RakuenSoftware/smooth-radiance)'s `libv20` kernels and `core/place/` scaffolding to remove the three verified source blockers, keeping our fork cleanly rebased on upstream `StillDeadcode/radiance`:

1. **Per-rank device capability and family tracking (`core/gpu_family.h`):** Relax the single-family engine gate so an `Engine` may bind ranks across distinct AMD families (`gfx110x` + `gfx906`) when every required operation on each rank has a verified native kernel plugin.
2. **Per-rank plugin dispatch (`core/plugin/select.cpp`):** Change plugin selection from one engine-wide `Geometry` / plugin table to per-rank device facts and plugin handles (`libr3d.so` on `gfx1100` ranks 0–1, `libv20.so` on `gfx906` rank 2), with architecture-specific weight packing and cache keys keyed by device arch.
3. **Decoupled `TP=2 + EP=3` execution topology:** Decouple attention/recurrent/shared trunk parallelism (`TP=2` across the two RX 7900 XTX cards) from routed expert parallelism (`EP=3` across both XTXs + MI50 32 GiB, naturally extensible to `EP=4..6`), supporting unequal per-device VRAM budgets, non-divisible expert counts, and device-side async activation dispatch/gather (avoiding per-layer CPU routing readbacks on the critical path).

### 3. Hardware-Gated Validation and MI50 Expansion Policy

- **Parallel Stage B software de-risking:** Begin per-rank plugin dispatch, unequal-budget planner tests, and non-divisible EP partitioning immediately using dual-XTX asymmetric VRAM mocks in software CI, explicitly labeled `software_verified` and never `physically_qualified`.
- **Stage A/C physical gate (upon MI50 arrival):** Qualify same-process `gfx1100` + `gfx906` HIP execution, bidirectional P2P/DMA matrix across all pairs, single-MI50 Radiance correctness, and 3-GPU `TP=2 + EP=3` Qwen4 35B (`Q6` matched baseline vs. dual-XTX, then `Q8` with `6 × 512K Q8 KV` slots and 24-hour soak).
- **Purchase gate:** A second MI50 (112 GiB) is approved **only** after the 3-GPU `2× XTX + 1× MI50` configuration passes the go/no-go matrix in [HETEROGENEOUS-AMD.md §5](../HETEROGENEOUS-AMD.md#5-gono-go-validation-for-buying-additional-mi50s) with measured throughput, overhead (`<= 1 GiB/GPU` target), numerical correctness, and stability evidence.

## Consequences

- Existing dual-XTX production deployments suffer zero risk of ROCm regression while mixed-AMD support matures in an isolated experimental lane.
- Leveraging upstream `libv20` and `core/place/` avoids reimplementing 20 Vega 20 HIP kernels from scratch.
- SmoothLLM's Radiance adapter ([ADR-0002](0002-engine-adapter-capability-contract.md)) automatically surfaces heterogeneous `TP=2 + EP=3` plans in SmoothGUI once qualified, without manual YAML or rank flags.

## Verification

- Software CI tests per-rank plugin resolution, unequal-budget expert placement, illegal-op rejection for `gfx906`, and homogeneous dual-XTX regression parity.
- Bare-metal qualification tuple (`tuples/0.5-gfx1100-gfx906-experimental.json`) promotes only after passing same-process HIP ABI tests, P2P matrix benchmarks, 3-repeat determinism, Q8 `6 × 512K` functional long-context checks, and 24-hour soak.
