# Userspace ISA dispatch and ABI qualification

Optimized CPU inference does not require forking Debian's `glibc` or `libstdc++`. Portable runtime ISA dispatch delivers the full AVX2/FMA/AVX-VNNI gain while keeping every package binary-compatible with stock Debian 13.

```mermaid
flowchart LR
    Bin["Unmodified Binary (llama-bench / llama-cli)"] -->|"GGML_BACKEND_DL"| DL{"Runtime CPUID Check"}
    DL -->|"Zen 2 (3970X)"| HSW["libggml-cpu-haswell.so (+144.5% pp64)"]
    DL -->|"Raptor Lake (14700K)"| ADL["libggml-cpu-alderlake.so (+442.2% pp512)"]
    DL -->|"Generic x86-64"| X64["libggml-cpu-x64.so (fallback)"]
    Bin -->|"Dynamic linker (glibc 2.41)"| HW["glibc-hwcaps/x86-64-v3/ (optional math DSOs)"]
```

## Settled measurements (2026-12-10)

- **Portable `GGML_BACKEND_DL` runtime dispatch:** Building `llama.cpp` with `-DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON -DGGML_NATIVE=OFF` auto-selected `libggml-cpu-haswell.so` on AMD Threadripper 3970X (**+144.52%** `pp64`, **+4.67%** `tg16` over `x86-64-v1`) and `libggml-cpu-alderlake.so` on Intel Core i7-14700K (**+442.2%** / `5.42x` `pp512`, **+126.5%** / `2.27x` `tg128` over `x86-64-v1`) ([BENCHMARK-RESULTS-0.1.md](BENCHMARK-RESULTS-0.1.md#9-userspace-cpu-dispatch-ggml_backend_dl-delivers-245x-amd-542x-intel)).
- **System `glibc-hwcaps/x86-64-v3` verified:** Debian 13 glibc `2.41` natively searches `glibc-hwcaps/x86-64-v3` on capable CPUs with zero `LD_PRELOAD` or `LD_LIBRARY_PATH`. Verified live dynamic-linker resolution on `.252`.
- **Avoid redundant rebuilds:** Debian Trixie's `libopenblas0-pthread` (`0.3.29+ds-3`) already dispatches CPU kernels at runtime. Never globally set `OMP_NUM_THREADS` or `OPENBLAS_NUM_THREADS`, and never ship `-march=native` inside portable packages.

## Dependency reachability and ABI audits

Static linking, bundled Python wheels (such as PyTorch/vLLM wheels), explicit `dlopen` paths, and container rootfs layers can bypass host library variants. Always inspect live mappings rather than assuming host libraries were loaded.

`smoothllm-diag abi <binary>` and `smoothllm-diag abi --pid <pid>` audit ELF `NEEDED`/`RUNPATH` entries and `/proc/<pid>/maps` for missing shared libraries, bundled wheel collisions, and mixed ROCm or CUDA generations. On `.252`, live `vLLM 0.35.0` mapped **273** DSOs with a single ROCm generation (`amd-rocm-10.2`), and both RTX 5080 CUDA `13.5` and Intel UHD 770 Vulkan builds passed with **0** missing libraries.

## Acceptance criteria for library variants

Compare identical upstream binaries with hwcaps masking where supported, verify the loaded path in `/proc/<pid>/maps`, and require a gain larger than `2.0σ` run-to-run variance before shipping any rebuilt shared library. Every variant must preserve Debian SONAMEs, symbol versions, hardening flags, and security update cadence.

## Sources

- [Debian Trixie `libopenblas0-pthread`](https://packages.debian.org/trixie/libopenblas0-pthread) and [`libopenblas0-openmp`](https://packages.debian.org/trixie/libopenblas0-openmp)
- [`ld.so(8)` (`glibc-hwcaps`)](https://manpages.debian.org/testing/manpages/ld-linux.8.en.html)
