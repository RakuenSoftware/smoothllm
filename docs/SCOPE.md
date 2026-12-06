# Scope, evidence and conventions

This is the single home for SmoothLLM's boundaries and research rules. Other documents link here instead of restating them.

## What SmoothLLM delivers

Ordered by how much the project depends on it:

1. **A qualified native compute environment.** Coherent, signed, upgradeable ROCm/HIP, CUDA, SYCL/Level Zero, Vulkan and CPU stacks on Debian Trixie and SmoothKernel. Each comes with a recorded kernel + driver + firmware + runtime tuple that has passed physical tests, plus recovery to the last known-good tuple. Stock Debian does not provide this today, and it is valuable even if no tuning ever beats the baseline.
2. **Reproducible OS comparisons.** A benchmark method and published raw results showing how unmodified inference applications behave on SmoothLLM against Debian, Ubuntu and CachyOS.
3. **Measured system defaults.** Kernel, userspace and tuning changes ship only where (2) shows a benefit larger than run-to-run variance, with rollback.

If (3) finds nothing worth shipping, SmoothLLM is still (1) plus (2). The docs should not promise performance beyond that.

## Non-goals

SmoothLLM is not an inference engine, model manager, inference API, proxy, cluster scheduler, agent framework or chatbot. Applications own model loading, placement, quantization, KV cache, tensor execution, batching, request scheduling, serving APIs and model lifecycle. That holds for llama.cpp, which already handles device selection, NUMA, tensor overrides, MoE offload and memory fitting itself.

- No mandatory daemon, launcher, engine adapter, model catalog or placement planner. The management plane is never in the inference path.
- Optional upstream applications may be packaged for convenience, unmodified and never as OS dependencies. Optimized application builds are a separate benchmark arm, not an OS result.
- Native execution is preferred. Containers are the user's choice for isolation or dependency compatibility.
- No mandatory desktop, Kubernetes, cloud account or external telemetry. Telemetry stays local by default.
- Application fixes, where warranted, go upstream.

## Application targets

| Application | Status |
|---|---|
| llama.cpp | Primary target: HIP, Vulkan, CPU, then CUDA and SYCL |
| vLLM | Secondary target. Upstream wheels and containers bundle their own libraries, so OS library variants may not reach them ([USERSPACE-ABI-RESEARCH](USERSPACE-ABI-RESEARCH.md)) |
| Radiance | **Upstream identity unconfirmed.** Its repository and version must be identified before any qualification work. Until then it appears only in this table |

## Evidence standard

- No performance or compatibility claim without reproducible physical measurements. Research documents describe hypotheses and experiments; they report no gains.
- Change one variable at a time against a matched baseline. Keep application binaries, flags, model hashes, firmware, clocks and power limits fixed ([BENCHMARKS](BENCHMARKS.md)).
- A capability being present (a Kconfig symbol, a driver parameter, a vendor feature) is not the same as it being active or beneficial. Verify the generated configuration, the exact source revision and runtime state.
- Compilation, DKMS success, a loader or enumeration alone is not a working stack. Gates require actual compute and numerical correctness.
- Thresholds come from baseline variance. Correctness, security and reliability failures block promotion.

## Safety guardrails for defaults

These apply to every proposed default unless measurements on specific qualified hardware justify an exception, and the exception is documented:

- Security mitigations, the IOMMU, ACS and watchdogs stay enabled.
- No global `LD_PRELOAD`, `LD_LIBRARY_PATH`, allocator replacement, CPU pinning, huge-page reservation, swap removal, busy polling or thread-count environment variables.
- No hard-coded CPU IDs or chiplet layouts. Discover topology at runtime.
- No overclocking, and no force-probing of unsupported hardware.
- Every default is reversible, keeps administrator overrides and leaves OS memory headroom.

## Kernel boundary

One shared SmoothKernel per architecture. LLM-specific policy belongs in packages, sysctls, udev rules, TuneD profiles and service configuration, not in a flavor-specific kernel fork. Kernel experiments use SmoothKernel's experimental variants (`VARIANT=…`, see SmoothKernel [docs/BUILDING.md](https://github.com/RakuenSoftware/smoothkernel/blob/main/docs/BUILDING.md#experimental-variants)). These variants never publish `linux-libc-dev` or metapackages and never enter the shared APT suite. Every shared kernel change is tested against the other Smooth flavors.

## Dated upstream facts

Upstream versions, release candidates, driver branches and vendor support matrices change weekly. Any document that records one must:

- state the date checked next to the fact ("as of 2026-12-05");
- link the primary source;
- never use a dated fact as a gate by itself. Gates name a qualified tuple, not "the latest".

Before a decision depends on a dated fact, re-check it and update the date. [LINUX-7.4-INTEGRATION](LINUX-7.4-INTEGRATION.md#refreshing-this-snapshot) contains the refresh procedure for the kernel baseline.
