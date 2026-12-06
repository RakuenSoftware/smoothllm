# Kernel and userspace research

Status: source/configuration audit and experiment design, not measured performance.

## Verified shared kernel baseline
Inspected SmoothKernel examples/smooth.env, configs/smooth-amd64.config and docs/KERNEL.md. Example pins 7.2.15, CachyOS 7.2.10 lane and ZFS 2.4.4; KERNEL.md still described 7.0.11 (updated in [SmoothKernel #35](https://github.com/RakuenSoftware/smoothkernel/pull/35), merged 2026-12-06); use generated configuration and exact source revision for experiments. The kernel compiles with `-march=x86-64 -mtune=generic` (the v1 baseline; mainline offers no v2 selection), although SmoothKernel's KERNEL.md claimed x86-64-v2 (also corrected there). AMD64 config enables BORE, SCHED_CACHE, PREEMPT_DYNAMIC, HZ=1000, NO_HZ_FULL, NUMA balancing by default, THP always, MGLRU enabled, DAMON/reclaim/LRU sort, compaction, HugeTLB, zswap (off by default), zram module. LTO_NONE is selected; example strips debug/BTF. NO_HZ_FULL and DAMON capabilities do not imply active runtime policies.

## Kernel build experiments
Preserve shared production kernel and use separately identifiable experimental packages. Compare GCC baseline, Clang without LTO, Clang ThinLTO, then AutoFDO and Propeller. Keep source, config, patches and compiler provenance; validate signed NVIDIA DKMS, OpenZFS, boot/recovery and other Smooth flavors. AutoFDO requires representative kernel samples, supported PMU and LLVM tooling; Propeller requires a further profiling round and LLVM 19+ per upstream docs. Documented AMD branch sampling uses Zen3 BRS or Zen4 LBR; do not assume Zen2 training support. Train on CPU/GPU/hybrid and concurrent workloads, validate on held-out workloads. Retain profiling artifacts separately from release packages. No security mitigations disabled.

## Runtime experiments
Use existing capabilities before adding patches. Compare BORE on/off, preemption modes, HZ 250/1000 builds, NO_HZ_FULL with housekeeping versus default, NUMA balancing on/off, THP always/madvise/never and supported mTHP sizes, compaction/defrag policies, MGLRU, DAMON off/on, zswap/zram and reclaim under controlled pressure. Test anonymous allocations separately from ordinary disk-backed model mmap; THP does not automatically cover all file mappings. HugeTLB requires explicit support/reservation. Avoid global affinity, huge-page reservation or swap disabling defaults. Record scheduler waits, migrations, faults, TLB events where available, memory bandwidth, PSI, GPU fence waits and end-to-end inference. Keep application flags fixed.

## Debian userspace
Prefer selective ABI-compatible library variants over full distribution rebuild. glibc-hwcaps supports automatic x86-64-v2/v3/v4 shared library lookup with generic fallback. Use normal multiarch library directories and package ownership, matching SONAME/symbol versions, dependencies and security updates. It does not automatically optimize executables or statically linked libraries. Profile OpenBLAS, Mesa, libdrm, LLVM, libstdc++, allocators and glibc before rebuilding; existing runtime ISA dispatch may already optimize hot paths. No global allocator preload. Compare generic and optimized packages with unchanged application binaries. CPU-specific executables are separate optional packages/benchmark arms. Verify ISA support through OS-aware detection.

## Native GPU packaging
Debian Trixie contains librocblas0 depending on libamdhip64-5, evidence that distro ROCm components exist but not proof of a modern coherent Radeon stack. Resolve exact dependency closure and GPU code object targets before selecting Debian versus vendor packages. Never mix incompatible ROCm generations. Repeat for NVIDIA driver/CUDA and Intel NEO/IGC/Level Zero/SYCL. Use clean Trixie chroots, apt simulation, package manifests, runtime loader checks and physical compute tests. No dependency closure or physical tests completed in this pass.

## References
- https://github.com/RakuenSoftware/smoothkernel/blob/main/configs/smooth-amd64.config
- https://github.com/RakuenSoftware/smoothkernel/blob/main/examples/smooth.env
- https://wiki.cachyos.org/features/kernel/
- https://wiki.cachyos.org/features/optimized_repos/
- https://docs.kernel.org/dev-tools/autofdo.html
- https://docs.kernel.org/dev-tools/propeller.html
- https://docs.kernel.org/admin-guide/mm/transhuge.html
- https://manpages.debian.org/testing/manpages/ld-linux.8.en.html
- https://packages.debian.org/en/trixie/librocblas0

Next: inspect actual build script and package dependency closure; run baseline physical benchmarks. No production kernel changes proposed without evidence.
