# Scope, evidence, and guardrails

This document defines SmoothLLM's boundaries, evidence rules, and default guardrails. Other documents link here rather than repeating them.

## Deliverables, in priority order

1. **A qualified native compute environment.** Signed, upgradeable, and recoverable ROCm/HIP, Vulkan, CPU, CUDA, and Intel stacks on Debian Trixie and SmoothKernel. Each stack ships as a recorded kernel, driver, firmware, and runtime tuple that passed physical compute tests, with rollback to the last known-good tuple. Stock Debian does not supply this today, and it stands on its own even without tuning gains.
2. **Reproducible OS comparisons.** A repeatable benchmark harness and published raw results comparing unmodified inference engines on SmoothLLM against Debian, Ubuntu, and CachyOS.
3. **Measured system defaults.** Kernel, userspace, and TuneD defaults ship only where controlled comparisons beat run-to-run variance (`2.0σ`) and remain reversible.

If a tuning hypothesis fails to beat noise, SmoothLLM keeps the safer default.

## Managed inference product extension (accepted direction 2026-12-17)

4. **First-class native managed inference and ecosystem-consistent administration.** Add a single SmoothLLM web interface for model preparation, deployment, scheduling, resource allocation, concurrent models, engine lifecycle, benchmarking and monitoring of llama.cpp, Radiance and Strata. Modernize the existing GUI toward the shared SmoothNAS/SmoothRouter design direction. This is a new P0 product workstream alongside the qualified compute and evidence deliverables above, not a replacement for them. See [managed inference](INFERENCE-PLATFORM.md), [GUI design](GUI-DESIGN.md) and [Roadmap](ROADMAP.md).

## Ownership boundary

SmoothLLM is an operating environment **and local inference management platform**, not an inference engine, hosted model catalog, distributed cluster scheduler or chat frontend. The management plane owns model artifact lifecycle, deployment intents and host scheduling/admission, per-device resource planning, optional API gateway routing and observation; engines retain actual model loading/execution, quantization kernels, tensor/expert placement implementation, KV-cache operations, token scheduling/batching and native APIs. External/native unmanaged apps continue to work without the managed layer.

```mermaid
flowchart TD
    subgraph Manager["SmoothLLM Management (SmoothGUI / API / smoothllm-ctl)"]
        M["Models, deployments, scheduling, reservations, lifecycle"]
    end
    subgraph App["Inference Engines (Managed or User-Owned)"]
        E1["llama.cpp / smooth-radiance / Strata / unmanaged engines"]
        E2["Model execution, quantization, KV cache, batching"]
    end
    subgraph OS["SmoothLLM Qualified OS"]
        O1["Pinned SmoothKernel + Firmware + ROCm/TheRock / Mesa / CUDA"]
        O2["TuneD Profiles, udev Rules, iommu=pt, Unit-Scoped N-Bank RAM"]
        O3["Diagnostics, Rollback, Idle Sleep / WoL"]
    end
    M -. "capability-aware config, lifecycle, no per-token dependency" .-> App
    App -->|"Standard HIP / Vulkan / CUDA / POSIX interfaces"| OS
```

- **Keep the management plane out of the computation path.** A first-class, optional managed inference gateway may route and stream requests. Native clients can always connect directly; no mandatory launcher, proxy or placement planner participates in per-token execution.
- **Preserve the unmodified-engine baseline.** Native managed packages do not become mandatory OS dependencies. Keep upstream versions and any extended/optimized application builds separately identifiable; reproduce OS comparisons with matched unmodified engines and benchmark modified engine work separately.
- **Prefer native bare-metal execution.** No required Docker/Kubernetes; containers remain the operator's choice for independently managed isolation or dependency pinning.
- **Keep telemetry local by default.** No desktop environment, cloud account or external reporting required.
- **Upstream-first application development.** Only maintain focused engine/runtime patches when justified (e.g. heterogeneous Radiance and gfx906 support); pin sources, test and upstream generally useful fixes. No unmanaged divergence of llama.cpp or vLLM.
- **One GUI for management.** Every supported managed deployment and scheduling operation (resource reservations, queues, priorities, activation windows, multi-model operation and recovery) is accessible in the SmoothLLM web UI as well as the versioned API. Use shared SmoothGUI components and follow the SmoothNAS and SmoothRouter design language; preserve all existing system management functionality.

## Application targets

| Application | Role | Notes |
|---|---|---|
| `llama.cpp` | Primary general-purpose managed engine | Qualified on HIP, Vulkan/RADV, and CPU (`0.1-gfx1100`); LXC-verified on CUDA 13.5 (`sm_120`) and Intel ANV Vulkan; `LlamaCppAdapter` shipped with unit-scoped `ram_banks` and Aimee Native `--slot-save-path` support |
| `smooth-radiance` | Primary AMD-specific managed engine | Rakuen's bare-metal Radiance fork (`2.11.0.31`, published in `smoothapt`); verified on dual RX 7900 XTX (`qwen4-iq6r`, `tp=2`, `i8` KV, `8x128k`) and live with `aimee-native-radiance`; heterogeneous `gfx906`/`gfx1100` awaits physical MI50 soak |
| `Strata` | Primary specialized managed engine | NVIDIA/MoE/memory-constrained acceleration candidate; `StrataAdapter` shipped with CMake guard enforcement (`sm_80+`, wave32/wave64 isolation) and `ram_banks`; physical hardware qualification remains |
| `vLLM` | Existing independent application/qualification target | Qualified on ROCm (`0.35.0`, `tp=2`). Retained for independent use; not a fourth first-class managed engine. Upstream wheels bundle libraries ([USERSPACE-ABI-RESEARCH](USERSPACE-ABI-RESEARCH.md)). |

Radiance, llama.cpp and Strata alone are the accepted first-class managed engines. Infernix is dropped, and other specialized engines are deferred. The roadmap adds single-host management; it does not mandate independent existing applications use the management stack.

## Evidence standard

- **Measure on physical hardware before claiming a win.** Research documents record hypotheses and test plans; measured outcomes live in [BENCHMARK-RESULTS-0.1.md](BENCHMARK-RESULTS-0.1.md).
- **Change one variable at a time.** Hold binaries, flags, model SHA-256, firmware, clocks, and power caps fixed across matched runs ([BENCHMARKS](BENCHMARKS.md)).
- **Verify runtime state, not just presence.** A Kconfig symbol or sysfs file existing does not prove it is active or beneficial. Record the resolved config, source revision, and live sysfs state.
- **Require compute correctness, not just compilation.** DKMS builds, loaders, and device enumeration do not pass a gate on their own. Gates require 3-repeat greedy determinism and clean ABI resolution (`0` missing shared libraries).
- **Gate on baseline variance.** Promotion fails on correctness, security, or reliability regressions regardless of throughput.

## Safety guardrails for defaults

Every shipped default obeys these constraints unless bare-metal measurements justify a documented exception:

- **Keep mitigations and watchdogs enabled.** CPU mitigations, PCIe ACS, and hardware watchdogs stay on. Dedicated bare-metal SmoothLLM installs enable `iommu=pt` (passthrough for host devices, keeping IOMMU hardware active while avoiding translated DMA page-table overhead; measured **+6.8% to +9.4%** multi-GPU `tp=2` throughput).
- **Forbid global library or thread overrides.** Never set global `LD_PRELOAD`, `LD_LIBRARY_PATH`, `HSA_OVERRIDE_GFX_VERSION`, allocator swaps, CPU pinning, huge-page reservations, swap removal, or thread-count environment variables. Unit-scoped runtime paths (`/opt/smoothllm/therock`) and N-bank RAM tuning (`SMOOTHLLM_RAM_BANKS`, `OMP_PROC_BIND=spread`, `OMP_PLACES=cores`) belong strictly inside each managed engine's `RenderedLaunchSpec.env`.
- **Discover topology at runtime.** Never hard-code CPU IDs or chiplet layouts.
- **Forbid overclocking and force-probing.** Stay inside factory power and clock specifications.
- **Keep every default reversible.** Preserve administrator overrides and leave OS memory headroom.

## Kernel boundary

SmoothLLM uses one shared [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel) per architecture. Inference policy belongs in APT pinning, sysctls, udev rules, TuneD profiles, and systemd units rather than a flavor-specific kernel fork.

Kernel experiments use SmoothKernel's `VARIANT=` build mode ([BUILDING.md](https://github.com/RakuenSoftware/smoothkernel/blob/main/docs/BUILDING.md#experimental-variants)). Variants never emit `linux-image-smoothkernel`, `linux-headers-smoothkernel`, or `linux-libc-dev`, and never enter the shared production APT suite. Every shared kernel change is checked against SmoothNAS, SmoothRouter, SmoothHTPC, and SmoothDesktop.

## Support tiers

- **`qualified`:** Passed bare-metal SmoothKernel boot, 18-check qualification gate, 3-repeat greedy determinism, ABI audit, sustained thermal stability, and last-known-good rollback on physical hardware.
- **`experimental`:** Passed packaging, VM, or Proxmox LXC compute verification, but awaits bare-metal SmoothKernel boot, signed DKMS, or physical hardware qualification.

## Dated upstream facts

Upstream kernels, driver branches, and vendor repos move weekly. Whenever a document cites one, record the date checked, link the primary source, and never use a dated fact as a release gate. Gates name a pinned tuple, not "the latest". See [LINUX-7.4-INTEGRATION.md](LINUX-7.4-INTEGRATION.md#refreshing-this-snapshot) for the kernel refresh procedure.
