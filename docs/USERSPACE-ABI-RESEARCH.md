# Userspace optimization and ABI qualification

Research: Debian Trixie OpenBLAS package metadata and glibc loader documentation. No package builds or physical benchmarks.

## Avoid redundant optimization
Trixie OpenBLAS 0.3.29+ds-3 amd64/arm64 packages already dispatch CPU kernels at runtime. pthread, OpenMP and serial variants exist. Compare nested threading and actual application linkage before rebuilding. Preserve LP64 versus ILP64 ABI distinctions. Do not globally set OMP_NUM_THREADS or OPENBLAS_NUM_THREADS; use controlled experiments.

## Selective optimized libraries
glibc-hwcaps supports x86-64-v2/v3/v4 directories beneath normal library search paths. Ship generic Debian-compatible fallback and optional ABI-identical optimized DSOs. v3 covers Zen2; v4 requires supported AVX512 features. Standard hwcaps does not select individual Zen generations. Do not put -march=native builds in portable packages. Compare -O2 baseline, -O3, LTO, PGO independently; preserve Debian hardening, SONAME, symbol versions, dependencies and security updates. Validate with readelf, abidiff, package install/upgrade/rollback and loader tests on supported and older CPUs. Do not globally replace glibc, libstdc++ or allocators in first release.

## Dependency reachability
Inspect actual runtime mappings (/proc/PID/maps, pldd where permitted), ELF NEEDED/RUNPATH and loader --list for trusted binaries. Static linking, bundled wheels, explicit dlopen paths and container root filesystems may bypass host variants. Inspect wheel contents and auditwheel show; do not rewrite third-party wheel dependencies or inject LD_PRELOAD globally. Measure after lazy loading and GPU initialization. Record loaded paths, package versions and hashes. No custom inference launcher. Prioritize libraries actually loaded and hot in profiles: libc memory routines, allocator, OpenMP, BLAS, compression, Mesa/Vulkan and GPU runtime components as appropriate. Vendor libraries may be binary-only and cannot be rebuilt.

## Acceptance
Compare identical upstream application binaries on stock Debian and SmoothLLM; optimized application builds separate. Profile prompt/decode/loading separately. Measure throughput, latency, memory, energy, numerical correctness and ABI regressions. Use hwcaps masking for controlled comparisons where supported; verify actual loaded variant. Require benefit beyond variance and maintenance cost before publishing. Keep package variants synchronized with security fixes; no unsupported foreign distro dependency upgrades.

## Sources
- https://packages.debian.org/trixie/libopenblas0-pthread
- https://packages.debian.org/trixie/libopenblas0-openmp
- https://manpages.debian.org/testing/manpages/ld-linux.8.en.html

No production changes. Actual dependency closure and application mapping audits remain outstanding.
