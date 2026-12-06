# Linux 7.4 integration target

Decision: Linux 7.4 is the intended shared SmoothKernel baseline for initial SmoothLLM qualification, independent of unconfirmed LTS designation. RC builds are experimental only.

## Verified upstream snapshot (as of 2026-12-05; partly re-checked 2026-12-06)
Kernel.org listed 7.4-rc5 (November 29) and stable 7.3.7 on 2026-12-05; on 2026-12-06 mainline was still 7.4-rc5 and stable had moved to 7.3.8. RC5 commit fe6ff8d5d675c01793b9f051d16055dd4aa75244. AMD December 3 fixes pull tag amd-drm-fixes-7.4-2026-12-03, tip e8d8f603c33aa045bf5636a49cea47818a9fe4df, is based on RC5, not proof of inclusion. Track merge ancestry. KFD selective queue fence/flush, GPUVM/userptr fixes, GFX11/12 fixes, UALink cleanup and GART alignment are qualification targets. September AMD pull includes P2P runtime PM, SDMA reset, UserQ, XNACK and trace changes. Map fixes to supported hardware; do not infer performance gains from changelogs. CachyOS mirror lists RC5 headers and NVIDIA open/580xx packages dated December 3; evidence of packaging, not runtime correctness. Inspect exact upstream patch sources before reuse. The facts in this section go stale within days; see [refreshing this snapshot](#refreshing-this-snapshot).

## Build blockers
Current recipes/build-kernel.sh fetches linux-$KERNEL_VERSION.tar.xz and checksum file from kernel.org v<major>.x stable directory, assumes matching source directory, constructs Debian version directly from KERNEL_VERSION, and emits production image/header metapackages unconditionally. RC source needs separately verified signed tag or prerelease archive and checksum/signature policy. Separate source revision, source directory, kernel release and Debian version. Use Debian 7.4~rc5 ordering (verify dpkg --compare-versions); unique ABI/localversion per experiment; isolated output and APT suite. Never promote RC metapackages or linux-libc-dev into production. Preserve stable fallback and signing. Existing unconditional profile overrides and shared build directory require fixes described in BUILD-PACKAGING-RESEARCH.md.

**Status of these blockers (resolved in [SmoothKernel #35](https://github.com/RakuenSoftware/smoothkernel/pull/35), merged 2026-12-06):** `KERNEL_VERSION=7.4-rc5` is accepted only together with `VARIANT`. It fetches `git.kernel.org/torvalds/t/linux-7.4-rc5.tar.gz` and requires a pinned `KERNEL_SOURCE_SHA256`, because the snapshot has no kernel.org checksum entry. The Debian version becomes `7.4~rc5-<N>~exp.<variant>`, and the kernel release comes from the tree (`7.4.0-rc5-<N>-smoothkernel-exp-<variant>`). That also fixes x.y.0 releases, whose `make kernelrelease` is `x.y.0`, not the constructed `x.y`. Variants never emit metapackages or `linux-libc-dev`. The snapshot tarball fetched on 2026-12-06 had SHA256 `f0571c1b8c3d456aba382c78b3e797ff586532074f06a4650bf4a5347c490899`. That is an observed value, not a signature check: verify the signed `v7.4-rc5` tag before trusting it. Build A below is `VARIANT=… KERNEL_PATCHES=none KERNEL_BORE=0`.

## Controlled build sequence
A: upstream 7.4 matched config GCC, no downstream patches.
B: compatibility-only patches, same compiler/config.
C: BORE-only delta against B, then full shared patch stack as separate D.
E: D with Clang no LTO; F: E with ThinLTO; G: profile-trained build only after F qualification. Use resolved config diffs, source/patch hashes, toolchain manifests and exact firmware/runtime packages. Config symbols unavailable upstream must be recorded, not silently equated. Compare existing stable SmoothKernel and stock Debian as external baselines. Keep security mitigations enabled. Rebase each patch with provenance, upstream overlap and applicability audit; reject fuzzy application and unnecessary duplicates.

## Gates
Build amd64/arm64 as applicable; boot/install/upgrade/rollback, signed headers and DKMS NVIDIA/OpenZFS, GPU enumeration and correctness, HIP/CUDA/SYCL/Vulkan, multi-GPU and memory pressure, suspend/reset where applicable, other Smooth flavors regression. Run unchanged inference workloads with fixed settings, repeat and report variance. No RC production release; stable 7.4 and actual compatibility gates required. No assumption of LTS status.

## Refreshing this snapshot

Before any decision depends on it, and at least at every new RC:

1. `curl -s https://www.kernel.org/finger_banner` for current mainline and stable versions. Update the dated line above.
2. Resolve the RC tag commit from linux-next or torvalds/linux and verify the signed tag (`git verify-tag`).
3. For each tracked AMD/DRM fixes tag, check ancestry with `git merge-base --is-ancestor <tip> <rc-tag>` instead of assuming inclusion.
4. Re-pin `KERNEL_SOURCE_SHA256` for the RC snapshot and record it here with the date.
5. When 7.4 final is released, switch to the stable kernel.org tarball and checksum path and drop the RC pin.

## Sources
- https://www.kernel.org/
- https://kernel.googlesource.com/pub/scm/linux/kernel/git/next/linux-next/+/refs/tags/v7.4-rc5
- https://lwn.net/Articles/1110301/
- https://lore-kernel.gnuweeb.org/amd-gfx/20261203185817.1823904-1-alexander.deucher%40amd.com/
- https://www.mail-archive.com/dri-devel%40lists.freedesktop.org/msg637233.html
- https://mirror.limda.net/cachy/repo/x86_64/cachyos/
- https://github.com/RakuenSoftware/smoothkernel/blob/main/recipes/build-kernel.sh

No build, patch application or hardware tests performed. No SmoothKernel production changes.
