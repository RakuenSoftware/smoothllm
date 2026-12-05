# Bare-metal performance design

Status: engineering targets and hypotheses, not benchmark results.

## Kernel
SmoothKernel already supplies BORE, dynamic preemption, HZ=1000, NUMA, cache scheduling, THP/HugeTLB, HMM, KFD, IOMMU, DMA-BUF, BPF and PSI. Reuse these capabilities. Its checked-in AMD64 config at design time disables PCI_P2PDMA, CGROUP_DMEM and IOMMUFD; evaluate enabling them in the shared kernel. BTF is stripped by default in the build environment; evaluate retaining BTF for portable eBPF diagnostics. Verify generated configs at each release, not stale documentation.

BORE is an EEVDF-derived burst-aware CPU scheduler. Hypothesis: shorter dispatch and synchronization delays improve first-token and tail latency under contention, concurrent inference, hybrid CPU/GPU workloads and interactive agents. Dedicated GPU-bound decoding may see little change; sustained CPU inference can trade latency for throughput. BORE does not increase memory bandwidth. Measure against identical kernel/config with BORE disabled (or a matched build if no runtime toggle). Compare preemption and timer settings separately. Do not claim gains until measured.

Evaluate PCI P2P DMA (not sufficient for CUDA/ROCm peer access), DMA-BUF, device-memory cgroups (driver-dependent), IOMMUFD, NUMA/cache locality, IRQ affinity, housekeeping cores, full tickless support and optional sched_ext inference-aware policies. BORE remains default; alternative scheduler policies are experimental. CXL memory is longer-term. Do not disable IOMMU/security mitigations or force unsafe power settings for performance.

## Hardware discovery and calibration
Inventory CPUID/ISA, physical cores/SMT, cache and chiplet topology, NUMA nodes/distances, memory channels and bandwidth, PCIe root complexes/link widths/speeds, GPU VRAM/architecture/interconnects, APUs/NPUs, storage, cooling and power. Use sysfs, hwloc, vendor APIs and measured capabilities; do not infer NUMA nodes from chiplets alone.

Discover -> measure -> evaluate -> optimize -> validate -> persist. Benchmark CPU memory bandwidth, GPU compute, host/device and peer transfers, storage and real inference. Sweep thread counts, affinity, NUMA policies, backends, batch sizes, offload and power profiles. Use bounded search, warmup and repeated measurements. Persist versioned machine profile keyed by hardware/firmware/kernel/runtime/engine/model workload. Invalidate relevant portions after changes; keep safe defaults and manual overrides. Revert unstable or regressive profiles.

## Tuning
- CPU: governor/boost, SMT, cache-aware worker affinity, dispatch threads, IRQ/housekeeping placement, cgroup weights and reservations.
- Memory: NUMA first-touch/binding/interleave, THP madvise versus always, explicit huge pages when supported, pinned memory budgets, reclaim, swap and pressure monitoring. Avoid blanket huge-page or memory-lock policies.
- GPU: supported clocks/power profiles, thermal limits, device allocation, PCIe link and peer capability; avoid overclocking by default.
- Storage: NVMe/Optane, read-ahead, I/O scheduler, mmap versus buffered loading, model cache, ZFS ARC limits and optional dataset snapshots. Avoid duplicate caching and starving inference memory.
- Telemetry: scheduler wait, GPU submission/fence latency, utilization, page faults, migrations, transfer bandwidth, storage stalls, power and thermal throttling; use sampled low-overhead instrumentation.

## Intel heterogeneous compute
Benchmark P-core/E-core placement on hybrid CPUs using hardware feedback and actual topology. Candidate policies place latency-sensitive dispatch on P-cores and management, downloads, telemetry and housekeeping on E-cores; benchmark tokenization and tensor workers on P-cores versus all cores. Verify BORE interaction with asymmetric scheduling; avoid rigid affinity defaults. Evaluate Xe compute scheduling, preemption and memory migration under sustained inference without compromising recovery. Integrated GPU workloads contend for system memory bandwidth; measure CPU/GPU concurrency and shared allocations. Qualify AMX on supported Xeon/Core hardware with OS permission and engine support. OpenVINO NPU auxiliary inference is a later energy-efficiency experiment; measure whole-system energy and operator coverage.

## Native builds
Keep shared kernel inclusive (x86-64-v2). Engine builds can target v2/v3 (AVX2/FMA), v4 (AVX-512), Zen 2/3/4/5, Intel AMX where OS and hardware support it, and ARM64 NEON/SVE. Select only after checking CPU and OS feature support. Prefer runtime dispatch where practical. Evaluate PGO/LTO/native compilation against reproducible generic builds; maintain fallback and build provenance.

## Placement
Treat RAM and VRAM as distinct pools with capacity, bandwidth, latency and transfer cost. Account for weights, KV cache, activations, scratch, runtime overhead and OS reserve. Select independent replicas, layer/tensor splits, CPU offload, expert placement (MoE), KV placement, pinned buffers, async transfers and persistent residency only when supported by the engine. Avoid oversubscription and unnecessary copies. Prefer measured topology over simplistic total VRAM. A placement planner must report infeasible requests and trade-offs, not silently OOM.

Reference development class: 32-core/64-thread Threadripper 3970X, 256 GB quad-channel DDR4-3600 (115.2 GB/s theoretical), dual RX 7900 XTX (24 GB each), Optane storage. Aggregate 304 GB is not unified usable model memory. Compare single GPU, dual GPU, independent replicas, CPU-only and hybrid dense/MoE workloads; measure actual bandwidth and peer staging.

## Policy profiles
Interactive: TTFT and inter-token tail latency. Throughput: aggregate tokens/sec and concurrency. Capacity: largest feasible model/context with acceptable latency. Efficiency: useful tokens/joule under sustained load. Multi-tenant: fairness, isolation and admission control. GPU-resident, hybrid, CPU and multi-GPU are execution classes, orthogonal to user objectives. Expose profiles and results through SmoothGUI.
