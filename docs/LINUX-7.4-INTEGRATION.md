# Linux 7.4 integration target

Decision: Linux 7.4 is the intended shared SmoothKernel baseline for initial SmoothLLM qualification, independent of unconfirmed LTS designation. RC builds are experimental only.

## Verified upstream snapshot (2026-12-05)
Kernel.org lists 7.4-rc5 (November 29) and stable 7.3.7. RC5 commit fe6ff8d5d675c01793b9f051d16055dd4aa75244. AMD December 3 fixes pull tag amd-drm-fixes-7.4-2026-12-03, tip e8d8f603c33aa045bf5636a49cea47818a9fe4df, is based on RC5, not proof of inclusion. Track merge ancestry. KFD selective queue fence/flush, GPUVM/userptr fixes, GFX11/12 fixes, UALink cleanup and GART alignment are qualification targets. September AMD pull includes P2P runtime PM, SDMA reset, UserQ, XNACK and trace changes. Map fixes to supported hardware; do not infer performance gains from changelogs. CachyOS mirror lists RC5 headers and NVIDIA open/580xx packages dated December 3; evidence of packaging, not runtime correctness. Inspect exact upstream patch sources before reuse.

## Build blockers
Current recipes/build-kernel.sh fetches linux-$KERNEL_VERSION.tar.xz and checksum file from kernel.org v<major>.x stable directory, assumes matching source directory, constructs Debian version directly from KERNEL_VERSION, and emits production image/header metapackages unconditionally. RC source needs separately verified signed tag or prerelease archive and checksum/signature policy. Separate source revision, source directory, kernel release and Debian version. Use Debian 7.4~rc5 ordering (verify dpkg --compare-versions); unique ABI/localversion per experiment; isolated output and APT suite. Never promote RC metapackages or linux-libc-dev into production. Preserve stable fallback and signing. Existing unconditional profile overrides and shared build directory require fixes described in BUILD-PACKAGING-RESEARCH.md.

## Controlled build sequence
A: upstream 7.4 matched config GCC, no downstream patches.
B: compatibility-only patches, same compiler/config.
C: BORE-only delta against B, then full shared patch stack as separate D.
E: D with Clang no LTO; F: E with ThinLTO; G: profile-trained build only after F qualification. Use resolved config diffs, source/patch hashes, toolchain manifests and exact firmware/runtime packages. Config symbols unavailable upstream must be recorded, not silently equated. Compare existing stable SmoothKernel and stock Debian as external baselines. Keep security mitigations enabled. Rebase each patch with provenance, upstream overlap and applicability audit; reject fuzzy application and unnecessary duplicates.

## Gates
Build amd64/arm64 as applicable; boot/install/upgrade/rollback, signed headers and DKMS NVIDIA/OpenZFS, GPU enumeration and correctness, HIP/CUDA/SYCL/Vulkan, multi-GPU and memory pressure, suspend/reset where applicable, other Smooth flavors regression. Run unchanged inference workloads with fixed settings, repeat and report variance. No RC production release; stable 7.4 and actual compatibility gates required. No assumption of LTS status.

## Sources
- https://www.kernel.org/
- https://kernel.googlesource.com/pub/scm/linux/kernel/git/next/linux-next/+/refs/tags/v7.4-rc5
- https://lwn.net/Articles/1110301/
- https://lore-kernel.gnuweeb.org/amd-gfx/20261203185817.1823904-1-alexander.deucher%40amd.com/
- https://www.mail-archive.com/dri-devel%40lists.freedesktop.org/msg637233.html
- https://mirror.limda.net/cachy/repo/x86_64/cachyos/
- https://github.com/RakuenSoftware/smoothkernel/blob/main/recipes/build-kernel.sh

No build, patch application or hardware tests performed. No SmoothKernel production changes.
