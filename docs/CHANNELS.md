# GPU userspace channels

SmoothLLM tracks current GPU userspace (ROCm, CUDA, Mesa and GPU firmware) on a Debian 13 base. It does this without mirroring or rebuilding vendor packages. A **channel package** adds one vendor apt source with a pinned copy of its signing key, plus apt preferences that stop that source from changing anything SmoothLLM has not qualified. The vendor packages still come straight from AMD, NVIDIA or Debian, signed by them.

The packages are built by [`packaging/build.sh`](../packaging/build.sh), checked by [`packaging/check-channels.sh`](../packaging/check-channels.sh) and released by [`.github/workflows/release.yml`](../.github/workflows/release.yml). smoothapt ingests them into a `smoothllm` suite once that suite and this repository are added to its configuration (and its GitHub token can read this private repository). They fit its model: smoothapt only republishes packages built by a Smooth* project's own release pipeline, never third-party ones.

## Packages

| Package | Adds | Pins |
|---|---|---|
| `smoothllm-rocm-repo` | AMD's native Debian 13 ROCm repository (`stable.repo.amd.com/rocm/core/packages/debian13`, key `D0F004A0…D5E02107`, expires 2029-01) | AMD's source supplies only `amdrocm*`. The unversioned metapackages (`amdrocm`, `amdrocm-core-sdk`, …) are blocked: they follow AMD's newest release |
| `smoothllm-cuda-repo` | NVIDIA's Debian 13 CUDA repository (key `02182E60…8793F200`) | NVIDIA's source is held at priority 100, so packages Debian also ships stay Debian's. Driver packages are held to the qualified branch (620) and follow its point releases. Conflicts with NVIDIA's own `cuda-keyring` |
| `smoothllm-mesa-backports` | trixie-backports (`main`, `non-free-firmware`) | Only `src:mesa` and `src:firmware-nonfree` follow backports. Everything else from backports stays on request only |

### Why the NVIDIA pin matters

NVIDIA's repository ships 55 package names Debian also has. Most are the driver, but it also ships **`dkms` and `dh-dkms`**. With NVIDIA's repository added the usual way (`cuda-keyring`), apt replaces Debian's `dkms` 3.2.2 with NVIDIA's 3.4.5, and every DKMS module, ZFS included, then builds with NVIDIA's DKMS. The channel package keeps Debian's.

## Use

```
apt install smoothllm-rocm-repo smoothllm-cuda-repo smoothllm-mesa-backports
apt update
apt install amdrocm-core-sdk10.2-gfx1100              # or amdrocm10.2-gfx1100 for the runtime only
apt install nvidia-kernel-open-dkms cuda-toolkit-13-5
apt upgrade                                            # Mesa and firmware move to backports
```

Install versioned packages: `amdrocm-core-sdk10.2-<gfx>` (or the all-architecture `amdrocm-core-sdk10.2`) and `cuda-toolkit-13-<N>`, never the unversioned `cuda` or `amdrocm*` metapackages. Removing a channel package with `apt purge` removes its source, key and pins.

## Checks

`check-channels.sh` installs the packages in a clean Debian 13 container against the vendors' live repositories. It asserts:
- `apt-get update` is clean;
- the unversioned ROCm metapackages have no candidate, while versioned ROCm 10.2 does;
- `dkms` and `dh-dkms` come from Debian;
- the NVIDIA driver, open DKMS module and `libcuda1` are on branch 620, and `cuda-toolkit-13-5` installs;
- Mesa and `firmware-amd-graphics` come from backports, while other backports packages (`linux-image-amd64`) do not;
- ROCm, CUDA, NVIDIA DKMS and Mesa resolve together, with `dkms` from Debian.

CI runs it on every change and weekly, so a vendor repository change that breaks an assumption fails a scheduled run.

The first run (2026-12-06, Debian 13.8 container on the reference host) passed all 17 checks, and the stack resolved to 231 packages. Negative controls:
- NVIDIA's `cuda-keyring` alone gives `dkms` 3.4.5 from NVIDIA;
- a wrong key file fails the build;
- `dpkg` refuses `smoothllm-cuda-repo` while `cuda-keyring` is installed.

## Qualifying a new release

- **ROCm:** a new AMD minor (10.3) installs side by side as `amdrocm-core-sdk10.3-*`; nothing moves on its own. Qualify it per [GPU-COMPATIBILITY](GPU-COMPATIBILITY.md#tracking-current-mesa-firmware-and-rocm), then update the docs and images to name it.
- **NVIDIA driver:** change `NVIDIA_BRANCH` in `build.sh` and the `^620\.` expectations in `check-channels.sh`, then release. Toolkits are versioned packages and need no channel change.
- **Mesa:** follows backports automatically. To hold a broken backports upload, release a channel version that pins `src:mesa` to the previous version.
- **Vendor key rotation:** replace the file in `packaging/keys/` and its fingerprint in `build.sh` in one reviewed commit. AMD's current key expires in January 2029.

## Not covered yet

- Per-GPU selection (`-gfx1100` vs all-architecture) is manual. An installer or diagnostics hook should pick it from the detected GPUs.
- A Rakuen Mesa rebuild ([SmoothKernel GRAPHICS](https://github.com/RakuenSoftware/smoothkernel/blob/main/docs/GRAPHICS.md)) for when backports lags.
- arm64. The NVIDIA source is x86_64 only; AMD's repository is amd64 only.
