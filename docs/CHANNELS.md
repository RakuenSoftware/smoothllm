# GPU userspace APT channels

SmoothLLM tracks current ROCm, CUDA, Mesa, and GPU firmware on Debian 13 without mirroring or rebuilding vendor binaries. Each channel package installs one vendor deb822 source, a pinned signing key, and APT preferences that prevent that source from replacing unqualified Debian packages.

```mermaid
flowchart LR
    subgraph Sources["Upstream Signed Repositories"]
        S1["Debian Trixie (main)"]
        S2["trixie-backports"]
        S3["smoothapt (common + smoothllm)"]
        S4["AMD ROCm 10.2 (legacy debian13)"]
        S5["NVIDIA CUDA (debian13, opt-in)"]
    end
    subgraph Pins["SmoothLLM APT Pin Policy"]
        P1["Allow: src:mesa, src:firmware-nonfree"]
        P2["Pinned SmoothKernel, smooth-radiance, smoothllm-rocm-therock* | Block (-1): linux-image-smoothkernel"]
        P3["Allow: amdrocm10.2-* | Block (-1): unversioned amdrocm, amdgpu-dkms"]
        P4["Allow: cuda-toolkit-13-5, nvidia-kernel-open-dkms (620) | Block (-1): cuda, cuda-drivers, nvidia-kernel-dkms, NVIDIA dkms"]
    end
    S1 --> Host["SmoothLLM Host"]
    S2 --> P1 --> Host
    S3 --> P2 --> Host
    S4 --> P3 --> Host
    S5 --> P4 --> Host
```

Channel packages are built by [`packaging/build.sh`](../packaging/build.sh), verified by [`packaging/check-channels.sh`](../packaging/check-channels.sh), and published through [`.github/workflows/release.yml`](../.github/workflows/release.yml) into `smoothapt`'s `smoothllm` suite (`RakuenSoftware/smoothapt` PR #12 and PR #13). That suite also publishes `Smoothinfer` (`smoothllm-backend-smoothinfer*`), `smooth-radiance`, `llama.cpp`, `aimee`, `aimee-native`, and SmoothLLM's default TheRock ROCm packages (`smoothllm-rocm-therock*`). `smoothllm-rocm-repo` remains for the legacy qualified ROCm 10.2 lane.

## Channel packages

| Package | Source added | Pin policy |
|---|---|---|
| `smoothllm-rocm-repo` | `stable.repo.amd.com/rocm/core/packages/debian13` (key `D0F004A0…D5E02107`, expires 2029-01) | Supplies only `amdrocm*`; blocks unversioned `amdrocm` and `amdrocm-core-sdk` metapackages at `-1` |
| `smoothllm-cuda-repo` | `developer.download.nvidia.com/compute/cuda/repos/debian13/x86_64/` (key `02182E60…8793F200`) | Held at priority `100` so shared Debian packages stay Debian's; driver pinned to branch `620`; conflicts with `cuda-keyring` |
| `smoothllm-mesa-backports` | `trixie-backports` (`main`, `non-free-firmware`) | Only `src:mesa` and `src:firmware-nonfree` track backports; all other backports packages remain opt-in |

## Why the NVIDIA pin blocks 55 overlapping packages

NVIDIA's Debian 13 repository ships 55 package names that also exist in Debian main, including **`dkms` and `dh-dkms`**. Installing NVIDIA's `cuda-keyring` directly causes APT to replace Debian's `dkms` (`3.2.2`) with NVIDIA's `dkms` (`3.4.5`), which then builds every kernel module on the host, including OpenZFS. Holding NVIDIA's origin at priority `100` keeps Debian's `dkms` intact.

## Pinned backend packages (`smoothapt` `public/smoothllm`)

Manifests in `packaging/backends/*.json` pin exact upstream commits and split GPU/NPU plugins so each host installs only the backends it has hardware for. `.github/workflows/release.yml` builds `smoothllm-aimee-cli`, `smoothllm-aimee-server`, `smoothllm-aimee-native`, `smoothllm-backend-smoothinfer` (CPU, Vulkan, XDNA, Intel NPU), and `smoothllm-backend-smoothinfer-hip` (multi-ISA ROCm 10.2 for `gfx906`, `gfx1100`, `gfx1103`, and `gfx1151`) on every `main` release, checks for zero dpkg file overlaps, bundles the offline packages into the SmoothLLM installer ISO, and publishes Sigstore-attested `.deb` and `.iso` assets for `smoothapt` (`public/smoothllm`):

| Component | Pinned tag / commit | Packages | License |
|---|---|---|---|
| `smoothinfer` | `v0.1.0-b4d18a7` (`b4d18a7`) | `smoothllm-backend-smoothinfer`, `-vulkan`, `-hip`, `-cuda`, `-xdna`, `-xpu`, `-intel-npu` | `Apache-2.0` |
| `radiance` | `v2.11.0.53-e125ba6` (`e125ba6`) | `smooth-radiance` + per-arch GPU packages (8 packages) | `Apache-2.0` |
| `llamacpp` | `v1.2.0` (`7b923e6`) | `smoothllm-backend-llamacpp` + CPU/Vulkan/HIP/CUDA splits (5 packages) | `MIT` |
| `aimee` | `v1.3.1` (`a2013a488`) | `smoothllm-aimee-cli`, `smoothllm-aimee-server` (single-binary `/usr/bin/aimee-embedded`, zero-HTTPS local UDS) | `AGPL-3.0-only` |
| `aimee-native` | `v0.3.8-7a374e8` (`7a374e8`) | `smoothllm-aimee-native` (9 models, local UDS auto-connect, `TCP_NODELAY` bridge, `--ingest-conversations`) | `AGPL-3.0-only` |
| `therock` | `1a6e9b33` | `smoothllm-rocm-therock` + per-arch targets under `/opt/smoothllm/therock` (8 packages) | `MIT AND Apache-2.0 WITH LLVM-exception` |

## Operator usage

```bash
apt install smoothllm-rocm-repo smoothllm-cuda-repo smoothllm-mesa-backports
apt update
apt install amdrocm-core-sdk10.2-gfx1100
apt install nvidia-kernel-open-dkms cuda-toolkit-13-5
apt upgrade
```

Always install versioned packages (`amdrocm-core-sdk10.2-<gfx>`, `cuda-toolkit-13-5`), never unversioned metapackages. Purging a channel package removes its source, key, and pin file cleanly.

## Automated checks

`packaging/check-channels.sh` runs in CI on every change and weekly inside a clean Debian 13 container against live vendor repositories. It verifies clean `apt-get update`, `-1` blocking of unversioned ROCm/CUDA metapackages, Debian ownership of `dkms`, NVIDIA branch `620` + `cuda-toolkit-13-5` resolution, and backports Mesa/firmware selection.

## Qualifying a new vendor release

- **ROCm minor release:** Installs side-by-side as `amdrocm-core-sdk10.3-*`; nothing upgrades automatically until qualified and updated in tuples.
- **NVIDIA driver branch:** Bump `NVIDIA_BRANCH` in `packaging/build.sh` and `check-channels.sh`, qualify, and release.
- **Mesa regression hold:** Release a channel pin holding `src:mesa` to the previous known-good version.
- **Key rotation:** Update `packaging/keys/` and the fingerprint assertion in `build.sh` in one reviewed commit.
