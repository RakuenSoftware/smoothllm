# CPU topology, bandwidth and ISA research

Status: source/configuration audit and upstream documentation review; no physical measurements.

## Findings
SmoothKernel canonical amd64 config enables X86_CPU_RESCTRL, RESCTRL_FS, RESCTRL_FS_PSEUDO_LOCK, PERF_EVENTS_AMD_UNCORE, modular Intel uncore PMU and frequency control, AMD/Intel pstate, SCHED_SMT and SCHED_MC. AMD BRS is disabled; investigate supported PMU and compiler profiling requirements before AutoFDO. Generated config and hardware support must be verified.

Linux resctrl exposes hardware-dependent Intel RDT and AMD QoS monitoring/allocation. Start with read-only cache occupancy and memory bandwidth monitoring; allocation and throttling are optional contention experiments, not default policies. Detect actual resctrl info resources and domain IDs. Do not equate cache domain with NUMA node. Uncore counters may count shared traffic and cannot always attribute it to a process. Avoid global perf_event_paranoid relaxation; restricted administrator profiling with least privilege CAP_PERFMON where needed. Measure tracing overhead.

## ISA and libraries
Upstream llama.cpp supports GGML_BACKEND_DL and GGML_CPU_ALL_VARIANTS, including x86 AVX2, AVX512, VNNI, BF16, AMX and ARM SVE/SME variants where supported. Optional upstream-compatible packages can use these rather than custom dispatch. Upstream build documentation distinguishes BLAS prompt processing benefits from generation; do not assume OpenBLAS rebuild accelerates decoding. Keep application builds fixed in OS comparisons; optimized builds separate. AMX requires application/library ARCH_REQ_XCOMP_PERM for tile data, adequate alternate signal stacks and OS support; permission cleared on exec. CPUID alone insufficient. No global AMX enablement workaround.

## Topology and power
Discover actual NUMA, LLC sharing, SMT siblings, PCI locality and CPU frequency driver. AMD pstate active/passive/guided require platform CPPC support; verify runtime scaling_driver, do not assume Zen2 workstation support. Compare EPP/governor and uncore frequency where available, with thermal and wall-power measurements. Compare default placement, NUMA local/interleave and optional LLC-aware affinity; avoid hardcoded chiplet layout or global SMT disablement. CPU thread counts are application settings; sweep as separate experiment, hold fixed for OS comparisons.

Reference 3970X quad-channel DDR4-3600 theoretical 115.2 GB/s decimal. For dense CPU-only batch-one decoding with 40 GB of weights read per token, illustrative weight-streaming ceiling 2.88 tokens/s at theoretical bandwidth, 2 tokens/s at hypothetical 80 GB/s sustained. Not a prediction: quantization, KV traffic, caching, compute and actual bytes read matter; MoE/hybrid differ. Measure STREAM and inference separately, actual memory controller traffic when available.

## Qualification
Compare fixed application/model on stock and SmoothKernel with same firmware, CPU count, thread settings, NUMA and clocks. Measure prompt/decode separately, bandwidth, LLC misses, migrations, context switches, cycles, energy and latency. Then isolate BORE, memory policy, EPP, SMT and optional resctrl contention controls. Repeat across CPU-only, hybrid, GPU-resident and concurrent workloads. Record counter availability and multiplexing. No mandatory inference launcher or orchestration.

## References
- https://docs.kernel.org/7.2/filesystems/resctrl.html
- https://docs.kernel.org/7.2/admin-guide/pm/amd-pstate.html
- https://docs.kernel.org/6.18/arch/x86/xstate.html
- https://docs.kernel.org/admin-guide/perf-security.html
- https://github.com/ggml-org/llama.cpp/blob/master/ggml/src/CMakeLists.txt
- https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md
- https://github.com/RakuenSoftware/smoothkernel/blob/main/configs/smooth-amd64.config

No production changes, builds or benchmarks performed.
