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

## 8. Deep-Dive Hardware & System Tuning Measurements (2026-12-10)

1. **Multi-GPU Peer-to-Peer Bandwidth (2× RX 7900 XTX, `16 GT/s PCIe x16`, ReBAR, ACS off):**
   - `torch.cuda.can_device_access_peer(0, 1)` and `(1, 0)`: **`True`**.
   - `GPU0 → GPU1` D2D (256 MiB × 20): **`13.25 GB/s`**; `Host(pinned) → GPU0` H2D: **`13.06 GB/s`**.
2. **`amdgpu` DPM & Power Profile (`power_dpm_force_performance_level`):**
   - `COMPUTE` (`manual` + profile `5`) alone: `pp512 +2.84%`, `tg128 +0.17%` (`within_noise`).
   - **`DPM=high` (`high`, applied by `smoothllm-performance/script.sh`):** `tg128` **`+10.57%`** (`67.22 ± 0.17` → **`74.33 ± 0.04 t/s`**, `improved`) and `pp512` up to **`2984.89 t/s`** (`+20.4%`).
   - **S3 Resume Fix:** Because `amdgpu` resets `power_dpm_force_performance_level` to `auto` on S3 resume, `execute_suspend_with_hooks()` now re-applies the active TuneD profile via `tuned-adm profile <active>` on wake.
3. **Optane 960 GB Cold Sequential Read-Ahead A/B (`20.27 GiB` shard, dropped caches):**
   - `ra=512 KiB`: `2.53 GiB/s` (`8.01s`); `ra=4096 KiB`: `2.53 GiB/s` (`8.01s`); `ra=16384 KiB`: `2.53 GiB/s` (`8.01s`).
   - Optane saturates its full `2.53 GiB/s` hardware read rate regardless of read-ahead; Radiance's ~0.8 GB/s load rate is CPU-side pinned-RAM/table unpacking, not storage I/O.
4. **Dynamic Preemption (`CONFIG_PREEMPT_DYNAMIC=y`, `/sys/kernel/debug/sched/preempt`, `DPM=high`):**
   - `preempt=full` vs. `preempt=lazy`: `pp512` `2984.89` vs. `2984.27 t/s` (`-0.02%`), `tg128` `68.30` vs. `68.15 t/s` (`-0.21%`) — `within_noise`. Keeping `preempt=full` default.
5. **Hybrid CPU+GPU MoE Offload & THP A/B (`55.86 GiB Qwen4-35B-A3B-Unbound-Q8_0`, `-ngl 32 -t 32`, `r=3`, NPS1 single-NUMA hardware-interleaved 256 GiB DDR4):**
   - `THP=madvise` (default): `pp512` `738.21 ± 32.89 t/s`, `tg128` `38.63 ± 0.18 t/s`.
   - `THP=always` (`defrag=defer+madvise`): `pp512` `740.49 ± 50.24 t/s` (`+0.31%`), `tg128` `38.53 ± 0.32 t/s` (`-0.26%`, `within_noise`).
   - `THP=never`: `pp512` `736.65 ± 28.95 t/s` (`-0.21%`), `tg128` `38.88 ± 0.12 t/s` (`+0.65%`, `within_noise`).
   - **Takeaway:** Keeping `THP=madvise` default avoids `khugepaged` compaction spikes with zero throughput loss on >48 GiB hybrid offload.
6. **Radiance `i8@8` Serving-Latency Sweep (`smoothllm-bench serve`, `qwen4-iq6r`, `max_tokens=128`) & `net1` 10GbE Coalescing A/B:**
   - `c=1` (`6/6 OK`): `72.62 chunks/s`, TTFT `p50` `29.60 ms` (`p99` `29.74 ms`), ITL `p50` `13.11 ms` (`p99` `14.58 ms`).
   - `c=4` (`12/12 OK`): `200.24 chunks/s` (`3.71 req/s`), TTFT `p50` `55.54 ms` (`p99` `82.72 ms`), ITL `p50` `18.11 ms` (`p99` `37.21 ms`).
   - `c=8` (`24/24 OK`): **`297.06 chunks/s`** (`5.48 req/s`), TTFT `p50` `76.92 ms` (`p99` `89.91 ms`), ITL `p50` `24.87 ms` (`p99` `47.13 ms`).
   - `net1` (`atlantic` 10GbE) LAN coalescing (`.253` → `.252:8000`, `n=12`): default (`rx=112µs, tx=510µs`) `ttft_p50=29.79 ms` / `itl_p50=14.21 ms` (`p99=15.07 ms`) vs. low-latency (`16/16µs`) `ttft_p50=29.77 ms` / `itl_p50=14.22 ms` (`p99=14.95 ms`) — `within_noise`; keeping driver default coalescing.
7. **IOMMU Passthrough (`iommu=pt`, `Default domain type: Passthrough` vs. `Translated`):**
   - **Multi-GPU P2P & H2D:** `GPU0 → GPU1` D2D `13.25` → **`14.22 GB/s` (`+7.3%`)**; `Host(pinned) → GPU0` H2D `13.06` → **`14.01 GB/s` (`+7.3%`)**.
   - **Radiance `i8@8` (`tp=2`, `qwen4-iq6r`):**
     - `c=1`: `72.62` → **`78.85 chunks/s` (`+8.6%`)**, TTFT `p50` `29.60` → **`27.36 ms` (`-7.6%`)**, ITL `p50` `13.11` → **`12.06 ms` (`-8.0%`)**.
     - `c=4`: `200.24` → **`219.09 chunks/s` (`+9.4%`)**, TTFT `p50` `55.54` → **`51.39 ms` (`-7.5%`)**, ITL `p50` `18.11` → **`16.44 ms` (`-9.2%`)**, ITL `p99` `37.21` → **`33.99 ms` (`-8.7%`)**.
     - `c=8`: `297.06` → **`317.23 chunks/s` (`+6.8%`)**, TTFT `p99` `89.91` → **`83.48 ms` (`-7.2%`)**, ITL `p50` `24.87` → **`22.86 ms` (`-8.1%`)**, ITL `p99` `47.13` → **`43.76 ms` (`-7.2%`)**.
   - **`llama-bench` HIP (`Q6_K`, `DPM=high`):** `tg128` `74.33 ± 0.04` → **`75.02 ± 0.64 t/s`** (`+0.93%`; **`+59.9%`** cumulative over stock Debian 13 `46.93 t/s`).
   - **Shipped:** Enabled `iommu=pt` by default in `iso/hooks/configure.sh`.
8. **CPU C-State Wakeup Cap (`force_latency=10` µs via `/dev/cpu_dma_latency` in `smoothllm-performance`):**
   - Radiance `i8@8` `c=8`: TTFT `p50` `76.92` → **`72.08 ms` (`-6.3%`)**, ITL `p99` `47.13` → **`46.52 ms`**; neutral on `c=1` (`72.49` vs. `72.62`) and `c=4` (`200.06` vs. `200.24`).
   - **Shipped:** Added `force_latency=10` to `packaging/tuned/profiles/smoothllm-performance/tuned.conf` (kept out of `smoothllm-general`/`smoothllm-efficiency` to preserve idle C6 power savings).
9. **SmoothKernel `7.2.15` `VARIANT=native-thinlto` (Clang 19 + ThinLTO + `CONFIG_X86_NATIVE_CPU=y`, with `iommu=pt`):**
   - **Radiance `i8@8` `c=8`:** `317.23` → **`323.96 chunks/s` (`+2.1%` over `7.2.15-93`, `+9.1%` over pre-`iommu=pt` baseline)**, `5.816` → **`5.976 req/s` (`+2.8%`)**, TTFT `p50` `73.74` → **`70.77 ms` (`-4.0%`)**, ITL `p99` `43.76` → **`43.43 ms`**.
   - **Radiance `c=1`/`c=4` & `llama-bench` HIP:** `c=1` `78.75 chunks/s`, `c=4` `218.12 chunks/s`, `llama-bench` HIP `tg128` **`75.22 ± 0.70 t/s`** (`+0.27%`, within noise), P2P `14.22 GB/s` / H2D `14.01 GB/s`.
10. **Combined Optimal Stack & True `tokens/sec` (`qwen4-iq6r`, `8 × 128k` slots, `tp=2`, `i8` KV, `native-thinlto` + `iommu=pt` + `DPM=auto`/`COMPUTE`):**
    - **`amdgpu` `gfx1100` `DPM=high` vs. `DPM=auto` + `COMPUTE` Finding:** While `DPM=high` helps layer-split `llama.cpp` (`+10.57%`) by preventing MCLK drops on an idle peer GPU, on lockstep `tp=2` Radiance both GPUs stay continuously active (MCLK naturally pinned at `1249 MHz`) and `DPM=high` **caps dynamic SCLK boost by `-8.4%`** (`296.2` vs. **`323.4 chunks/s`** at `c=8`). Updated `packaging/tuned/profiles/smoothllm-performance/script.sh` to select `5 COMPUTE` and leave DPM at `auto`.
    - **Controlled `smoothllm-bench compare-serve` (Old Baseline `7.2.15-93` + `iommu=Translated` + `DPM=high` → New Optimal `native-thinlto` + `iommu=pt` + `DPM=auto`/`COMPUTE`, `max_tokens=128`):**
      - `c=1`: `72.62` → **`78.92 chunks/s` (`+8.66%`)**, TTFT `p50` `29.60` → **`27.27 ms` (`-7.89%`)**, ITL `p50` `13.11` → **`12.05 ms` (`-8.09%`)**.
      - `c=4`: `200.24` → **`220.88 chunks/s` (`+10.31%`)**, TTFT `p99` `82.72` → **`69.87 ms` (`-15.54%`)**, ITL `p99` `37.21` → **`33.88 ms` (`-8.95%`)**.
      - `c=8`: `297.06` → **`323.40 chunks/s` (`+8.87%`, `+10.05%` req/s)**, TTFT `p50` `76.92` → **`67.56 ms` (`-12.17%`)**, ITL `p99` `47.13` → **`42.81 ms` (`-9.15%`)**.
      - `c=8` long-context (~2k prompt, `8/8`): **`288.41 chunks/s`** (`5.962 req/s`), TTFT `p50=197.85 ms`, ITL `p50=23.23 ms` (`p99=28.15 ms`).
    - **True Steady-State `completion_tokens/sec` (`usage.completion_tokens / s`, `max_tokens=512`, unique prompts, MTP `num-speculative-tokens: 6`):**
      - `c=1`: **`190.9 tok/s`** aggregate (**`193.2 tok/s`** per slot, `31.2 ms` TTFT, `2.34 tok/chunk`).
      - `c=2`: **`309.6 tok/s`** aggregate (**`163.2 tok/s`** per slot, `48.8 ms` TTFT, `2.50 tok/chunk`).
      - `c=4`: **`483.5 tok/s`** aggregate (**`131.5 tok/s`** per slot, `79.4 ms` TTFT, `2.34 tok/chunk`).
      - `c=8` (all 8×128k slots): **`680.4 tok/s`** aggregate (**`94.9 tok/s`** per slot, `4,096` tokens in `6.02 s`, `95.8 ms` TTFT, `2.44 tok/chunk`).

---

## 9. Power Management & Rollback Verification

- **Idle Auto-Sleep + Pre/Post-Sleep Hooks + Wake-on-Demand:** Verified full cycle (`smoothllm-sleepd` stops `radiance.service` → re-arms `wol g` on all physical NICs to prevent `r8169` dropping `Wake-on: d` → S3 suspend `rc=0` → Wake-on-LAN via `smoothllm-wake proxy` on LXC `123` → re-arms `wol g` & re-applies active TuneD profile → automatic `radiance.service` restart → live inference).
- **Rollback Readiness:** Last-known-good snapshot recorded at `/var/lib/smoothllm/snapshots/last-known-good.json`; `grub-reboot` verified live between `7.2.15-93-smoothkernel` and `6.12.121+deb13-amd64` with automatic return to default `7.2.15-93-smoothkernel`.

---

## 10. Proxmox LXC Candidate Qualification: Intel i7-14700K, Intel UHD 770 & NVIDIA RTX 5080 (2026-12-10)

> **Scope note:** Executed inside a temporary Debian 13 (`trixie`, `amd64`) LXC on a Proxmox VE hypervisor (`7.0.14-30-pve`, host NVIDIA driver `620.70.10`). Because these runs are LXC-virtualized rather than bare-metal SmoothKernel boots, [`0.3-rtx5080-cuda`](../tuples/0.3-rtx5080-cuda.json) and [`0.4-intel-sycl-vulkan`](../tuples/0.4-intel-sycl-vulkan.json) remain `experimental` per [SCOPE.md](SCOPE.md#support-tiers).

- **Model:** `qwen2.5-0.5b-instruct-q4_k_m.gguf` (`462.96 MiB`, `630.17 M` params, sized to fit within the hypervisor's `1417 MiB` free RTX 5080 VRAM alongside active production containers).
- **SmoothLLM NVIDIA APT Policy Verification:** Tested `packaging/apt/smoothllm-nvidia-cuda.sources` + `packaging/apt/91-smoothllm-nvidia-pins.pref` live against NVIDIA's `debian13/x86_64` repo:
  - Blocked (`Pin-Priority: -1`, `Candidate: (none)`): `cuda`, `cuda-drivers`, `nvidia-kernel-dkms`.
  - Pinned (`Pin-Priority: 900`): `nvidia-kernel-open-dkms` (`620.70.10-1`), `cuda-toolkit-13-5` (`13.5.1-1`).

### GPU Backends (`-p 512 -n 128 -r 5 -ngl 99`)

| Device & Stack | `pp512` | `tg128` | ABI Audit (`ldd`) | 3× Greedy Determinism (`--temp 0 --seed 42`) |
|---|---:|---:|---|---|
| **NVIDIA GeForce RTX 5080** (`sm_120`, CC `12.0`, CUDA `13.5.79`, driver `620.70.10`) | `62396.97 ± 11539.43 t/s` | **`935.51 ± 2.56 t/s`** | **PASS** (`0` missing; `libcudart`/`libcublas` `.13` from `/usr/local/cuda-13.5/lib64`) | **PASS** (`40fd5ef6…`) |
| **Intel UHD Graphics 770** (RPL-S `0x8086:0xa780`, Mesa `26.1.6-1~bpo13+1` ANV Vulkan `1.4.354`) | `788.93 ± 0.80 t/s` | **`37.77 ± 0.11 t/s`** | **PASS** (`0` missing; `libvulkan.so.1`) | **PASS** (`40fd5ef6…`) |

> Cross-vendor determinism check: NVIDIA RTX 5080 (CUDA 13.5 `sm_120`) and Intel UHD 770 (Mesa 26.1.6 ANV Vulkan) produced the **exact same SHA-256** (`40fd5ef62529430475218330fc432c746ce2b62bf86dea5a1deebc5f079f4691`) across all 3 repeats each.

### Intel Core i7-14700K CPU (`x86-64-v3` + `avx_vnni`, 8-vCPU LXC, `-p 512 -n 128 -r 3 -t 8`)

| Build | Dispatched Variant | `pp512` | `tg128` | Speedup vs. `x86-64-v1` |
|---|---|---:|---:|---|
| Generic `x86-64-v1` | static baseline | `44.91 ± 1.45 t/s` | `27.90 ± 5.01 t/s` | baseline |
| Portable `GGML_BACKEND_DL` | `libggml-cpu-alderlake.so` (auto) | **`243.52 ± 4.22 t/s`** | **`63.20 ± 0.36 t/s`** | **`+442.2%` (`5.42×`) `pp512` / `+126.5%` (`2.27×`) `tg128`** |

---

## 11. Experimental Linux `7.4-rc6` Bare-Metal Qualification (2026-12-10)

> **Experimental only:** Built via SmoothKernel `VARIANT=` isolation (`linux-image-7.4.0-rc6-94-smoothkernel-exp-*`, no metapackages, production `7.2.15` untouched so SmoothRouter/SmoothNAS never ingest `7.4-rc6`). Full patch audit and migration table in [LINUX-7.4-INTEGRATION.md](LINUX-7.4-INTEGRATION.md#72--74-patch-audit--experimental-isolation-2026-12-10).

- **Build A (`VARIANT=rc6-upstream`, GCC, `KERNEL_BORE=0`, unpatched, `iommu=pt`, `DPM=auto`):**
  - Radiance `8×128k` (`qwen4-iq6r`, `max_tokens=512`): `c=1` `193.6 tok/s`, `c=4` **`495.6 tok/s`**, `c=8` `664.6 tok/s` (`95.6 tok/s`/slot); P2P `14.22 GB/s` / H2D `14.01 GB/s`; `llama-bench` HIP `75.08 t/s` (`tg128`), Vulkan `56.29 t/s` (`tg128`).
- **Full 7.2→7.4 Stack (`VARIANT=rc6-bore-thinlto`, Clang 19 + ThinLTO + `X86_NATIVE_CPU` + BORE `sched_bore=1` + all 9 SmoothKernel patches, `iommu=pt`, `DPM=auto`):**
  - **Radiance `8×128k` (`max_tokens=512`, new all-time records):** `c=1` **`194.1 tok/s`** (ITL `p50=11.98 ms`, `p99=13.30 ms`), `c=2` **`312.6 tok/s`**, `c=4` `486.6 tok/s` (TTFT `50.11 ms`), **`c=8` `686.7 tok/s` aggregate / `98.5 tok/s` per slot** (4,096 tokens in `5.96 s`, TTFT **`66.09 ms`**).
  - **`llama-bench` (`Q6_K`, `DPM=auto`):** HIP `pp512` **`2568.15 ± 57.40 t/s`**, `tg128` `68.87 ± 0.18 t/s` (`+2.45%` over `7.2.15` `DPM=auto` `67.22`); Vulkan/RADV `pp512` **`2648.97 ± 23.43 t/s`** (`+1.7%` vs BORE=0), `tg128` `56.59 ± 0.06 t/s`.
