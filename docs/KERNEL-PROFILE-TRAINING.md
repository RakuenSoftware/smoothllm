# Linux 7.4 compiler profile training

Research only; no build or hardware qualification. Upstream documentation describes AutoFDO and Propeller, with LLVM 19+ for Propeller and a separate profile converter. Verify exact 7.4 tag Kconfig and tool versions before building. Distributed ThinLTO is an additional upstream Kconfig candidate, not confirmed in target tag; compare ordinary ThinLTO first.

## Build and artifact contract
Pin source commit, patch hashes, resolved config, compiler/linker versions, build flags, build ID, vmlinux and module debug artifacts. Preserve unstripped vmlinux in private build artifacts even if installed packages are stripped. Profile conversion must use matching binary. Do not silently reuse profiles after source/config/toolchain changes. Separate profile collection and production signing; publish profile provenance and hashes, not raw traces containing addresses or sensitive workload data.

## Stages
1. GCC baseline, Clang baseline, Clang ThinLTO; identical patch stack and config except required compiler dependencies.
2. Enable CONFIG_AUTOFDO_CLANG, boot training build, collect supported kernel branch samples, convert using pinned upstream tooling. Rebuild with CLANG_AUTOFDO_PROFILE.
3. Enable CONFIG_PROPELLER_CLANG on AutoFDO build, collect a second profile against that exact binary, convert to compile and link layout profiles, rebuild with CLANG_PROPELLER_PROFILE_PREFIX and AutoFDO profile. Compare each stage independently.
4. Qualify DKMS, signing, boot, GPU correctness and all Smooth flavors. Profile-guided shared kernel must not regress other workloads.

## Hardware
Intel LBR, AMD Zen3 BRS/Zen4 LBR and arm64 SPE are documented paths; verify actual PMU events and branch stack samples. Zen2 3970X is not established as a suitable branch-profile collector. It remains a useful validation target; train on supported hardware and test transferability. Do not substitute generic cycles samples without converter support.

## Training and holdout
Train on a balanced mixture of cold model load, warm GPU inference, CPU/hybrid inference, concurrent serving, memory pressure and ordinary OS workloads (storage/network/desktop). Use fixed workload durations and explicit weights; avoid raw sample dominance by one long workload. Hold out models, hardware and workload patterns. Measure kernel CPU time, cycles, instruction/cache misses, faults, context switches, TTFT, decode throughput, tail latency and energy. Repeat randomized boot order and report variance. Compare profile-instrumented untrained build separately to distinguish instrumentation effects. Kernel PGO cannot directly optimize GPU kernels or userspace SIMD loops; proprietary modules may not benefit. No guaranteed speedup.

## Sources
- https://www.kernel.org/doc/html/latest/dev-tools/propeller.html
- https://www.kernel.org/doc/html/latest/dev-tools/autofdo.html
- https://github.com/torvalds/linux/blob/master/arch/Kconfig
- https://lists.openwall.net/linux-kernel/2024/10/23/1830
