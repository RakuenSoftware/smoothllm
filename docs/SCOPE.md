# Scope, evidence, and guardrails

This document defines SmoothLLM's boundaries, evidence rules, and default guardrails. Other documents link here rather than repeating them.

## Deliverables, in priority order

1. **A qualified native compute environment.** Signed, upgradeable, and recoverable ROCm/HIP, Vulkan, CPU, CUDA, and Intel stacks on Debian Trixie and SmoothKernel. Each stack ships as a recorded kernel, driver, firmware, and runtime tuple that passed physical compute tests, with rollback to the last known-good tuple. Stock Debian does not supply this today, and it stands on its own even without tuning gains.
2. **Reproducible OS comparisons.** A repeatable benchmark harness and published raw results comparing unmodified inference engines on SmoothLLM against Debian, Ubuntu, and CachyOS.
3. **Measured system defaults.** Kernel, userspace, and TuneD defaults ship only where controlled comparisons beat run-to-run variance (`2.0σ`) and remain reversible.

If a tuning hypothesis fails to beat noise, SmoothLLM keeps the safer default.

## Ownership boundary

SmoothLLM is an operating environment, not an inference engine, model catalog, proxy, cluster scheduler, or chat frontend. Inference applications own model loading, placement, quantization, key-value (KV) cache, batching, and serving APIs.

```mermaid
flowchart TD
    subgraph App["Application Layer (User Owned)"]
        E1["llama.cpp / vLLM / Radiance"]
        E2["Model weights, quantization, KV cache, batching"]
    end
    subgraph OS["SmoothLLM Layer (OS Owned)"]
        O1["Pinned Kernel + Firmware + Compute Runtimes"]
        O2["TuneD Profiles, udev Rules, iommu=pt"]
        O3["Diagnostics, Rollback, Idle Sleep / WoL"]
    end
    App -->|"Standard HIP / Vulkan / CUDA / POSIX interfaces"| OS
```

- **Keep the management plane out of the inference path.** No mandatory launcher, engine wrapper, or placement planner sits between a client and an inference server.
- **Keep upstream engines unmodified.** Convenience packages remain optional and never become OS dependencies. Optimized application builds are benchmarked as a separate run, not credited to the OS.
- **Prefer native bare-metal execution.** Containers stay the operator's choice for isolation or dependency pinning.
- **Keep telemetry local by default.** No desktop environment, Kubernetes, cloud account, or external reporting is required.
- **Send application fixes upstream.** SmoothLLM does not maintain private forks of `llama.cpp` or `vLLM`.

## Application targets

| Application | Role | Notes |
|---|---|---|
| `llama.cpp` | Primary target | Qualified on HIP, Vulkan/RADV, and CPU (`0.1-gfx1100`); LXC-verified on CUDA `13.5` (`sm_120`) and Intel ANV Vulkan |
| `vLLM` | Secondary target | Qualified on ROCm (`0.35.0`, `tp=2`). Upstream wheels bundle libraries, so OS library variants may not reach them ([USERSPACE-ABI-RESEARCH](USERSPACE-ABI-RESEARCH.md)) |
| Radiance | Live operator target | Verified on dual RX 7900 XTX (`qwen4-iq6r`, `tp=2`, `i8` KV, `8x128k` slots); managed optionally via `smoothllm-admin` and `smoothllm-sleepd` pre-sleep hooks |

## Evidence standard

- **Measure on physical hardware before claiming a win.** Research documents record hypotheses and test plans; measured outcomes live in [BENCHMARK-RESULTS-0.1.md](BENCHMARK-RESULTS-0.1.md).
- **Change one variable at a time.** Hold binaries, flags, model SHA-256, firmware, clocks, and power caps fixed across matched runs ([BENCHMARKS](BENCHMARKS.md)).
- **Verify runtime state, not just presence.** A Kconfig symbol or sysfs file existing does not prove it is active or beneficial. Record the resolved config, source revision, and live sysfs state.
- **Require compute correctness, not just compilation.** DKMS builds, loaders, and device enumeration do not pass a gate on their own. Gates require 3-repeat greedy determinism and clean ABI resolution (`0` missing shared libraries).
- **Gate on baseline variance.** Promotion fails on correctness, security, or reliability regressions regardless of throughput.

## Safety guardrails for defaults

Every shipped default obeys these constraints unless bare-metal measurements justify a documented exception:

- **Keep mitigations and watchdogs enabled.** CPU mitigations, PCIe ACS, and hardware watchdogs stay on. Dedicated bare-metal SmoothLLM installs enable `iommu=pt` (passthrough for host devices, keeping IOMMU hardware active while avoiding translated DMA page-table overhead; measured **+6.8% to +9.4%** multi-GPU `tp=2` throughput).
- **Forbid global library or thread overrides.** Never set global `LD_PRELOAD`, `LD_LIBRARY_PATH`, allocator swaps, CPU pinning, huge-page reservations, swap removal, or thread-count environment variables.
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
