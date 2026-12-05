# Build and packaging investigation

Status: source audit and vendor documentation review; no builds or dependency solver runs.

## SmoothKernel build audit
Source: recipes/build-kernel.sh in SmoothKernel. CONFIG_SOURCE and LOCALVERSION are configurable, but apply_smoothkernel_profile forces SCHED_BORE, PREEMPT and HZ_1000 after seeding. A config seed alone cannot create a scheduler control. The script also emits production image/header metapackages unconditionally, shares a build directory keyed by version/architecture, and generates linux-libc-dev with a non-variant package version. BUILD_NUMBER is recalculated from the repository despite the comment describing an override. The final make invocation removes MAKEFLAGS, so compiler settings must be passed consistently to both configuration and build invocations. STRIP_DEBUG_INFO=0 merely skips stripping; it does not enable BTF by itself. Existing signing, DKMS header postinst and host-tool dependency checks are useful; release key availability and actual boot remain unverified.

Propose explicit experimental variant, isolated build/output directory, compiler selection (LLVM=1 where applicable), post-profile config fragment and resolved config assertions. Suppress production metapackages and boot hooks, avoid publishing experimental linux-libc-dev, give packages unique release/version identity and keep them in a separate APT suite. Preserve production defaults. Test GCC baseline, Clang non-LTO, ThinLTO, BORE control, HZ and preemption independently. Validate headers and actual DKMS compilation/load for NVIDIA and ZFS; do not assume Clang/LTO compatibility. No SmoothKernel edits in this investigation.

## Native GPU packaging candidates
AMD ROCm 7.2.4 vendor Debian instructions use Noble repositories; newer AMD documentation describes a dedicated Debian13 repository. Verify release availability and GPU matrix before choosing; do not mix generations. Avoid wildcard high-priority vendor pinning and external AMDGPU DKMS unless explicitly qualified. NVIDIA CUDA guide lists Debian13; use versioned toolkit/runtime packages separately from matched driver packages. Intel NEO upstream releases provide matched GMM/IGC/Level Zero GPU debs and checksums; Debian package search shows modern intel-compute-runtime in testing/unstable but not Trixie. Prefer a coherent backport to importing unstable binaries or Ubuntu PPAs. Intel oneAPI toolkit repo is separate from GPU driver stack. Keep shared Mesa/firmware ownership intact.

## Dependency closure protocol
Use clean Trixie amd64 chroots with signed, pinned repository snapshots. Record apt-cache policy and apt-get -s install output for each vendor runtime and combined installation. Reject unexpected base package replacement, removal, foreign distro upgrades or external kernel driver installation. Inspect dpkg-deb metadata, ELF NEEDED/SONAME, symbol versions, loader paths, firmware and licenses. Install in disposable chroot, run loader checks; physical boot and compute tests remain mandatory. Split runtime and development metapackages; preserve ordinary upstream app installation. Test llama.cpp native builds and vLLM upstream wheels/containers separately; Python wheels may bundle libraries, so OS library variants do not necessarily affect them. Radiance upstream identity still needs confirmation. No application orchestration.

## References
- https://github.com/RakuenSoftware/smoothkernel/blob/main/recipes/build-kernel.sh
- https://rocm.docs.amd.com/projects/install-on-linux/en/develop/install/install-methods/package-manager/package-manager-debian.html
- https://rocmdocs.amd.com/en/latest/install/rocm.html
- https://docs.nvidia.com/cuda/cuda-installation-guide-linux/
- https://github.com/intel/compute-runtime/releases
- https://packages.debian.org/search?keywords=intel-compute-runtime&searchon=sourcenames
- https://packages.debian.org/sid/source/intel-compute-runtime
