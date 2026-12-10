# Kernel compiler profile training (AutoFDO and Propeller)

Status: research plan. ThinLTO is verified on `7.2.15` and `7.4-rc6`; AutoFDO and Propeller await a profiling host with hardware branch sampling.

## Hardware constraint

AutoFDO and Propeller require hardware branch sampling: Intel LBR, AMD Zen 3 BRS / Zen 4 LBR, or ARM64 SPE. The `.252` reference host (Threadripper 3970X, Zen 2) lacks a documented branch-sampling path, so it serves as a holdout validation target rather than a profile collector.

## Build and artifact contract

Pin source commit, patch hashes, resolved `.config`, compiler and linker versions, build ID, and unstripped `vmlinux` artifacts. Profile conversion must run against the exact matching `vmlinux`. Never reuse profiles across source, config, or toolchain bumps, and publish profile provenance hashes rather than raw traces containing kernel addresses.

## Staged qualification sequence

1. **Compiler baselines:** Compare GCC, Clang without LTO, and Clang ThinLTO on identical source and config (Clang ThinLTO already verified on `7.2.15` and `7.4-rc6`).
2. **AutoFDO (`CONFIG_AUTOFDO_CLANG`):** Boot the training build on supported hardware, collect branch samples across balanced workloads, convert with pinned upstream tooling, and rebuild with `CLANG_AUTOFDO_PROFILE`.
3. **Propeller (`CONFIG_PROPELLER_CLANG`, LLVM 19+):** Collect a second profile against the AutoFDO binary and rebuild with `CLANG_PROPELLER_PROFILE_PREFIX`.
4. **Cross-flavor gates:** Verify DKMS, module signing, GPU correctness, and SmoothNAS / SmoothRouter / SmoothHTPC parity before any shared promotion.

## Training and holdout discipline

Balance training samples across cold load, GPU inference, hybrid offload, concurrent serving, memory pressure, and ordinary storage/network workloads so no single loop dominates. Hold out models and hardware, and test the instrumented untrained build separately to isolate instrumentation overhead. Kernel PGO cannot optimize GPU shaders or userspace SIMD loops.

## Sources

- [Linux AutoFDO documentation](https://docs.kernel.org/dev-tools/autofdo.html)
- [Linux Propeller documentation](https://docs.kernel.org/dev-tools/propeller.html)
- [Linux `arch/Kconfig`](https://github.com/torvalds/linux/blob/master/arch/Kconfig)
