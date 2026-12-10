# Bare-Metal Qualification & Benchmark Results (Milestone 0.1 / 0.2)

Recorded **2026-12-10** on the dedicated bare-metal SmoothLLM reference host following the [evidence standard](SCOPE.md#evidence-standard) and [benchmark methodology](BENCHMARKS.md).

## 1. Host & Immutable Runtime Manifest

- **Hardware:** AMD Ryzen Threadripper 3970X (32C/64T, `x86-64-v3`), 256 GiB DDR4, 2× AMD Radeon RX 7900 XTX (`gfx1100`, 24 GiB VRAM each, ReBAR enabled, `16.0 GT/s PCIe x16`), Intel Optane 960 GB NVMe (`sched=none`, `ra=4096 KiB`).
- **OS & Userspace:** Debian GNU/Linux 13 (`trixie`, `amd64`), glibc 2.41, `amdrocm10.2-gfx1100` (`10.2.0-2`), `mesa-vulkan-drivers` (`26.1.6-1~bpo13+1`), `firmware-amd-graphics` (`20260916-1~bpo13+1`).
- **SmoothKernel Candidate:** `7.2.15-93-smoothkernel` (`CONFIG_SCHED_BORE=y`, `sched_bore=1`, `CONFIG_PREEMPT=y`, `CONFIG_HZ=1000`, `CONFIG_HSA_AMD=y`).
- **Stock Debian 13 Baseline:** `6.12.121+deb13-amd64` (identical userspace, identical `llama.cpp` commit `758aae5` binaries, identical model file, identical `smoothllm-performance` TuneD profile, `--require-idle`).
- **Runtime Manifest SHA-256:** `10b504c3e7aa50b32b33e02e9217754a20def3b7b94cb15cac19084b60b0ef7e`.
- **Qualification Gate:** `smoothllm-diag gate /usr/share/smoothllm/tuples/0.1-gfx1100.json --binary llama-cli` → **18/18 PASS** (`tier=qualified`).

---

## 2. Controlled A/B: Stock Debian 13 (`6.12.121`) vs. SmoothKernel (`7.2.15-93`)

- **Model:** `Qwen4-35B-A3B-Unbound-Q6_K` (50 GiB, 2-shard GGUF, `-p 512 -n 128 -r 5`, `--require-idle`).
- **Verdict threshold:** `smoothllm-bench compare` (`2.0σ` combined-variance threshold).

### HIP (`ROCm 10.2.0-2`, `llama.cpp` `build-hip`)

| Test | Stock Debian 13 (`6.12.121+deb13-amd64`) | SmoothKernel (`7.2.15-93-smoothkernel`) | Delta | Verdict (`2.0σ`) |
|---|---:|---:|---:|---|
| `pp512` | `2298.11 ± 120.89 t/s` | `2478.45 ± 70.55 t/s` | `+7.85%` | `within_noise` |
| `tg128` | `46.93 ± 0.03 t/s` | **`67.22 ± 0.17 t/s`** | **`+43.24%`** | **`improved`** |

### Vulkan / RADV (`Mesa 26.1.6-1~bpo13+1`, `llama.cpp` `build-vulkan`)

| Test | Stock Debian 13 (`6.12.121+deb13-amd64`) | SmoothKernel (`7.2.15-93-smoothkernel`) | Delta | Verdict (`2.0σ`) |
|---|---:|---:|---:|---|
| `pp512` | `2613.73 ± 7.92 t/s` | `2609.11 ± 18.52 t/s` | `-0.18%` | `within_noise` |
| `tg128` | `56.48 ± 0.07 t/s` | **`57.58 ± 0.06 t/s`** | **`+1.95%`** | **`improved`** |

> SmoothKernel `7.2.15-93-smoothkernel` delivered a **+43.24%** token-generation uplift on multi-GPU ROCm/HIP (`67.22` vs. `46.93 tok/s`) and a statistically significant **+1.95%** token-generation uplift on Vulkan/RADV (`57.58` vs. `56.48 tok/s`) on identical hardware and userspace.

---

## 3. TuneD Profile A/B (`7.2.15-93-smoothkernel`, HIP, `--require-idle`, `r=5`)

| Profile | `pp512` | `tg128` | Delta vs. `smoothllm-general` (`tg128`) | Verdict (`2.0σ`) |
|---|---:|---:|---:|---|
| `smoothllm-general` | `2512.35 ± 127.98 t/s` | `66.42 ± 0.26 t/s` | baseline | — |
| `smoothllm-performance` | `2478.45 ± 70.55 t/s` | **`67.22 ± 0.17 t/s`** | **`+1.21%`** | **`improved`** |
| `smoothllm-efficiency` | `2472.71 ± 124.92 t/s` | `67.06 ± 0.46 t/s` | `+0.97%` | `within_noise` |

---

## 4. Correctness, Determinism & Sustained Thermal Stability

- **3-Repeat Greedy Determinism (`--temp 0 --seed 42`, `scripts/smoke-test-compute.sh`):**
  - **HIP (`build-hip`):** **PASS** (`deterministic: true`, `sha256: 7d9033a103392fa71a38631502605963df61074fe8fbea4b566d567400b28ff4`).
  - **Vulkan/RADV (`build-vulkan`):** **PASS** (`deterministic: true`, `sha256: f53697625177ae4e2eb1a14ba53e8b3d809bac232445ee6e8716d54094fa9afe`).
  - **CPU fallback (`-ngl 0 -t 32`):** Verified (`pp64 = 32.63 t/s`, `tg16 = 15.46 t/s`).
- **Sustained Thermal & Power Monitor (`smoothllm-bench monitor --interval 1.0 --max-temp-c 95`, HIP `r=8`):**
  - `thermal_stable: true`, **0 excursions**.
  - GPU junction max: `50.0°C` (edge max `42.0°C`, mem max `57.0°C`); CPU `Tctl` max: `50.1°C`.
  - GPU `amdgpu.PPT`: mean `105.06 W`, max `187.0 W`.

---

## 5. Milestone 0.2: Unmodified Upstream vLLM (ROCm, TP=2) Qualification

- **Server:** Unmodified upstream `vllm 0.35.0+rocm101` (`torch 2.13.0+rocm10.1.0`) in isolated Python 3.14 venv (`/opt/bench/vllm-venv`), serving `Qwen/Qwen2.5-1.5B-Instruct` with `--tensor-parallel-size 2` across both RX 7900 XTX GPUs.
- **Harness:** `scripts/qualify-vllm-rocm.sh`.
- **Live `/proc/<pid>/maps` ABI Audit:** **PASS** (`273` mapped DSOs, `rocm_generations: ["amd-rocm-10.2"]`).

| Scenario | Requests (OK) | Throughput | TTFT p50 | ITL p50 | ITL p99 |
|---|---:|---:|---:|---:|---:|
| `interactive_c1` (`c=1`) | `10 / 10` | `4.63 req/s` | `13.4 ms` | `3.19 ms` | `3.93 ms` |
| `moderate_c4` (`c=4`) | `16 / 16` | `8.97 req/s` | `18.6 ms` | `3.93 ms` | `7.37 ms` |
| `concurrent_c16` (`c=16`) | `32 / 32` | `42.41 req/s` | `33.5 ms` | `5.27 ms` | `6.28 ms` |

---

## 6. Milestone 0.3: BORE Scheduler Isolation & BTF / `sched_ext` Decision

Isolated `kernel.sched_bore=0` vs. `kernel.sched_bore=1` on the identical `7.2.15-93-smoothkernel` kernel, identical binaries, identical `Qwen4-35B-A3B-Unbound-Q6_K` model, and identical `smoothllm-performance` TuneD profile (`--require-idle`, `r=5`):

| Backend | Test | BORE Off (`sched_bore=0`) | BORE On (`sched_bore=1`) | Delta | Verdict (`2.0σ`) |
|---|---|---:|---:|---:|---|
| **HIP** (`ROCm 10.2`) | `pp512` | `2554.32 ± 64.15 t/s` | `2478.45 ± 70.55 t/s` | `-2.97%` | `within_noise` |
| **HIP** (`ROCm 10.2`) | `tg128` | `67.15 ± 0.16 t/s` | `67.22 ± 0.17 t/s` | `+0.11%` | `within_noise` |
| **Vulkan/RADV** (`Mesa 26.1.6`) | `pp512` | `2578.20 ± 54.28 t/s` | `2609.11 ± 18.52 t/s` | `+1.20%` | `within_noise` |
| **Vulkan/RADV** (`Mesa 26.1.6`) | `tg128` | `56.48 ± 0.04 t/s` | **`57.58 ± 0.06 t/s`** | **`+1.95%`** | **`improved`** |

- **Takeaway:** 100% of the `+1.95%` Vulkan/RADV `tg128` uplift over stock Debian 13 (`56.48` → `57.58 t/s`) is attributable to BORE (`sched_bore=1`) improving bursty CPU↔GPU command submission, with zero regression on HIP (`+0.11%`, within noise). The `+43.24%` HIP `tg128` uplift over stock Debian 13 `6.12.121` comes from the Linux `7.2.15` `amdgpu`/KFD driver stack + `HZ=1000` / preemption.
- **BTF & `sched_ext` Decision:** Keep BTF and `sched_ext` **disabled** in production SmoothKernel for Milestone 0.3. BORE (`sched_bore=1`) already delivers the measured scheduling win without adding BTF/BPF LSM overhead or kernel size; revisit only if a future eBPF scheduler demonstrates a >2σ improvement over BORE on bare metal.

---

## 7. Milestone 0.4: `glibc-hwcaps` (`x86-64-v3`) Userspace Evaluation

- **Loader & runtime-dispatch verification:**
  - Debian 13 glibc `2.41` (`/lib64/ld-linux-x86-64.so.2 --help`) natively detects and searches `glibc-hwcaps/x86-64-v3` and `glibc-hwcaps/x86-64-v2` on Threadripper 3970X; verified live dynamic linker resolution (`libggml-cpu.so.1 => .../glibc-hwcaps/x86-64-v3/libggml-cpu.so.1`) with zero `LD_PRELOAD`.
  - Verified portable upstream `llama.cpp` runtime ISA dispatch (`-DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON -DGGML_NATIVE=OFF`), which builds `libggml-cpu-{x64,sse42,haswell,skylakex,icelake,sapphirerapids,zen4}.so` and auto-selects `x86-64-v3` (`haswell`) at runtime with full portability and zero Debian library forks:
- **CPU-only A/B (`Qwen4-35B-A3B-Unbound-Q6_K`, `-p 64 -n 16 -r 3`, `t=32`):**

| Test | Generic `x86-64` (v1) | Static `x86-64-v3` | Portable `GGML_BACKEND_DL` | Delta (DL vs. v1) | Verdict (`2.0σ`) |
|---|---:|---:|---:|---:|---|
| `pp64` | `51.98 ± 0.79 t/s` | `118.47 ± 15.12 t/s` | **`127.09 ± 1.62 t/s`** | **`+144.52%`** | **`improved`** |
| `tg16` | `16.78 ± 0.27 t/s` | `17.55 ± 0.04 t/s` | **`17.56 ± 0.06 t/s`** | **`+4.67%`** | **`improved`** |

- **Takeaway:** Portable `GGML_BACKEND_DL` runtime dispatch achieves the full **2.45× (`+144.5%`)** prompt-eval speedup and **+4.67%** token-generation speedup on CPU inference without forking Debian's core `glibc`/`libstdc++` packages. System-level `glibc-hwcaps/x86-64-v3` remains verified and available for shared math libraries when an application links against them directly.

---

## 8. Power Management & Rollback Verification

- **Idle Auto-Sleep + Pre/Post-Sleep Hooks + Wake-on-Demand:** Verified full cycle (`smoothllm-sleepd` stops `radiance.service` → S3 suspend `rc=0` → Wake-on-LAN via `smoothllm-wake proxy` on LXC `123` → automatic `radiance.service` restart → live inference).
- **Rollback Readiness:** Last-known-good snapshot recorded at `/var/lib/smoothllm/snapshots/last-known-good.json`; `grub-reboot` verified live between `7.2.15-93-smoothkernel` and `6.12.121+deb13-amd64` with automatic return to default `7.2.15-93-smoothkernel`.
