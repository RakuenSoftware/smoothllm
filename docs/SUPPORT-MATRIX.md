# SmoothLLM Hardware & Runtime Support Matrix

> Generated directly from `tuples/*.json` via `smoothllm-diag matrix`. Do not claim `qualified` tier until bare-metal boot, compute correctness, and rollback gates pass ([SCOPE](SCOPE.md)).

| Tuple ID | Milestone | Tier | Checked | OS | Kernel | Reference Hardware | Stacks |
|---|---|---|---|---|---|---|---|
| `smoothllm-0.1-cpu-vulkan-candidate` | 0.1 | **experimental** | 2026-12-08 | debian trixie (amd64) | `7.2.15-93-smoothkernel` | AMD Radeon RX 7900 XTX (RADV), CPU fallback (x86_64) | Vulkan/Mesa >= 26.1.0 (`trixie-backports`); CPU |
| `smoothllm-0.1-gfx1100-candidate` | 0.1 | **qualified** | 2026-12-10 | debian trixie (amd64) | `7.2.15-93-smoothkernel` | AMD Radeon RX 7900 XTX | ROCm 10.2 (`amdrocm10.2-gfx1100`); Vulkan/Mesa >= 26.1.0 (`trixie-backports`); CPU |
| `smoothllm-0.3-rtx5080-cuda-candidate` | 0.3 | **experimental** | 2026-12-08 | debian trixie (amd64) | `7.2.15-93-smoothkernel` | NVIDIA GeForce RTX 5080 (GB203, Blackwell) | CUDA (`nvidia-kernel-open-dkms`, `cuda-toolkit-13-5`); CPU |
| `smoothllm-0.4-intel-sycl-vulkan-candidate` | 0.4 | **experimental** | 2026-12-08 | debian trixie (amd64) | `7.2.15-93-smoothkernel` | Intel Arc A770, Intel Arc B580, Intel Core Ultra iGPU | Vulkan/Mesa >= 26.1.0 (`trixie-backports`); CPU |

## Notes

- **`smoothllm-0.1-cpu-vulkan-candidate`** (`tuples/0.1-cpu-vulkan.json`): Candidate Milestone 0.1 fallback tuple for CPU and Mesa RADV/Vulkan on Debian Trixie amd64 without ROCm or CUDA vendor repositories.
- **`smoothllm-0.1-gfx1100-candidate`** (`tuples/0.1-gfx1100.json`): Qualified Milestone 0.1 bare-metal tuple for dual AMD RX 7900 XTX (gfx1100) on Debian Trixie amd64 (Threadripper 3970X, 256 GiB DDR4, Optane). Verified 2026-12-10 on 7.2.15-93-smoothkernel: 18/18 gate pass, ROCm 10.2.0-2 + Mesa 26.1.6 + firmware 20260916, 3-repeat greedy determinism on HIP & Vulkan, idle llama-bench (HIP pp512=2478.5/tg128=67.22 t/s; Vulkan pp512=2609.1/tg128=57.58 t/s), TuneD A/B (+1.21% tg128 on smoothllm-performance), thermal stability (max 50C junction, 0 excursions), S3 sleep/WoL wake with pre/post-sleep hooks, and recorded LKG rollback snapshot (7.2.15-87 fallback).
- **`smoothllm-0.3-rtx5080-cuda-candidate`** (`tuples/0.3-rtx5080-cuda.json`): Candidate Milestone 0.3 tuple for NVIDIA RTX 5080 (GB203, Blackwell, sm_120) on Debian Trixie amd64 with SmoothKernel, nvidia-kernel-open-dkms, and CUDA 13.5 toolkit. CUDA 13.5 compute was verified in an LXC on driver 615.71.09, and nvidia-kernel-open-dkms 620.70.10 built against SmoothKernel 7.2.15-87 in a VM; bare-metal GPU boot and signed Secure Boot DKMS remain required before promotion.
- **`smoothllm-0.4-intel-sycl-vulkan-candidate`** (`tuples/0.4-intel-sycl-vulkan.json`): Candidate Milestone 0.4 tuple for Intel Arc A770/B580 and Core Ultra GPUs on Debian Trixie amd64 using in-tree xe/i915 drivers and Mesa ANV Vulkan (trixie-backports). SYCL/Level Zero qualification awaits physical Intel hardware and CI runners.
