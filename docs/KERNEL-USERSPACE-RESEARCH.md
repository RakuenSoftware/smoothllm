# Kernel and userspace research

This document audits SmoothKernel's baseline config and tracks kernel-build and Debian userspace experiments. Measured outcomes live in [BENCHMARK-RESULTS-0.1.md](BENCHMARK-RESULTS-0.1.md).

## Shared kernel baseline (verified 2026-12-10)

Production SmoothKernel (`7.2.15`, `configs/smooth-amd64.config`) compiles with `-march=x86-64 -mtune=generic` (v1 baseline), GCC, and `LTO_NONE`, with BTF and DWARF debug info stripped. It enables BORE, `SCHED_CACHE`, `PREEMPT_DYNAMIC`, `HZ=1000`, `NO_HZ_FULL`, NUMA balancing, MGLRU, DAMON, HugeTLB, `amdgpu`/KFD, and Intel `i915`/`xe`.

Experimental builds use SmoothKernel's `VARIANT=` mode ([SmoothKernel #35](https://github.com/RakuenSoftware/smoothkernel/pull/35)), which never emits `linux-image-smoothkernel` or `linux-libc-dev`.

## Settled kernel experiments

- **BORE (`sched_bore=1` vs. `0`):** Delivered **+1.95%** Vulkan/RADV `tg128` (`57.58` vs. `56.48 t/s`) and stayed neutral on HIP (`+0.11%`).
- **Dynamic preemption (`full` vs. `lazy`):** Neutral (`-0.21%` `tg128`). Kept `preempt=full`.
- **BTF and `sched_ext`:** Kept disabled in production SmoothKernel.
- **Clang 19 + ThinLTO + `CONFIG_X86_NATIVE_CPU=y` (`VARIANT=native-thinlto` and `VARIANT=rc6-bore-thinlto`):** On `7.2.15`, raised Radiance `c=8` throughput by **+2.1%** (`317.23` to `323.96 chunks/s`) and cut TTFT `p50` by **-4.0%**. On Linux `7.4-rc6` + BORE, set new records (**686.7 tok/s** at `c=8`, **194.1 tok/s** at `c=1`).

## Userspace strategy

Prefer portable runtime ISA dispatch (`GGML_BACKEND_DL`) and selective `glibc-hwcaps/x86-64-v3` shared libraries over rebuilding Debian core packages. Both are verified on Debian 13 glibc `2.41` with zero `LD_PRELOAD` ([USERSPACE-ABI-RESEARCH.md](USERSPACE-ABI-RESEARCH.md)).

## Native GPU packaging

Debian Trixie's stock `librocblas0` links `libamdhip64-5` (ROCm 5.7), which is too old for current `llama.cpp` HIP. SmoothLLM pulls pinned ROCm `10.2` from AMD's native Debian 13 repository, Mesa `26.1.6` from `trixie-backports`, and opt-in CUDA `13.5` from NVIDIA's Debian 13 repository ([CHANNELS.md](CHANNELS.md)).

## References

- [SmoothKernel `configs/smooth-amd64.config`](https://github.com/RakuenSoftware/smoothkernel/blob/main/configs/smooth-amd64.config)
- [Linux AutoFDO](https://docs.kernel.org/dev-tools/autofdo.html) and [Propeller](https://docs.kernel.org/dev-tools/propeller.html)
- [Linux Transparent Hugepages](https://docs.kernel.org/admin-guide/mm/transhuge.html)
- [`ld.so(8)` (`glibc-hwcaps`)](https://manpages.debian.org/testing/manpages/ld-linux.8.en.html)
