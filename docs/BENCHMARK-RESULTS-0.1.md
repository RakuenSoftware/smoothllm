# Bare-metal, LXC, and Linux 7.4-rc6 qualification results

Recorded **2026-12-10** following [SCOPE.md](SCOPE.md#evidence-standard) and [BENCHMARKS.md](BENCHMARKS.md). Every bare-metal comparison holds application binaries, model SHA-256, firmware, and flags fixed while varying one OS parameter at a time.

```mermaid
xychart-beta
    title "HIP Decode Progression (Qwen4-35B-A3B Q6_K tg128, tok/s)"
    x-axis ["Debian 13 6.12", "SmoothKernel 7.2", "SK + DPM=high", "SK + iommu=pt", "SK native-thinlto"]
    y-axis "Tokens per second" 40 --> 80
    bar [46.93, 67.22, 74.33, 75.02, 75.22]
```

## 1. Host manifest: `0.1-gfx1100` passes 18/18 checks

- **Hardware (`.252`):** AMD Ryzen Threadripper 3970X (32C/64T, `x86-64-v3`, NPS1), 256 GiB quad-channel DDR4, 2x AMD Radeon RX 7900 XTX (`gfx1100`, 24 GiB each, ReBAR on, `16.0 GT/s PCIe x16`), 960 GB Intel Optane NVMe.
- **Userspace:** Debian GNU/Linux 13 (`trixie`, `amd64`), glibc `2.41`, `amdrocm10.2-gfx1100` (`10.2.0-2`), `mesa-vulkan-drivers` (`26.1.6-1~bpo13+1`), `firmware-amd-graphics` (`20260916-1~bpo13+1`).
- **Kernels compared:** Stock Debian `6.12.121+deb13-amd64`, SmoothKernel `7.2.15-93-smoothkernel`, experimental `7.2.15-93-smoothkernel-exp-native-thinlto`, and experimental Linux `7.4-rc6` (`rc6-upstream` and `rc6-bore-thinlto`).
- **Runtime manifest SHA-256 (`7.2.15-93`):** `10b504c3e7aa50b32b33e02e9217754a20def3b7b94cb15cac19084b60b0ef7e`.
- **Qualification gate:** `smoothllm-diag gate /usr/share/smoothllm/tuples/0.1-gfx1100.json --binary llama-cli` returns **18/18 PASS** (`tier=qualified`).

## 2. Stock Debian 13 vs. SmoothKernel: +43.24% HIP decode, +1.95% Vulkan decode

Model: `Qwen4-35B-A3B-Unbound-Q6_K` (`49.67 GiB`, 2-shard GGUF, `-p 512 -n 128 -r 5`, `--require-idle`, identical `llama.cpp` `758aae5` binaries, `smoothllm-performance` profile). Verdict uses `smoothllm-bench compare` at `2.0σ`.

| Backend | Test | Stock Debian 13 (`6.12.121`) | SmoothKernel (`7.2.15-93`) | Delta | Verdict (`2.0σ`) |
|---|---|---:|---:|---:|---|
| **HIP (`ROCm 10.2`)** | `pp512` | `2298.11 ± 120.89 t/s` | `2478.45 ± 70.55 t/s` | `+7.85%` | `within_noise` |
| **HIP (`ROCm 10.2`)** | `tg128` | `46.93 ± 0.03 t/s` | **`67.22 ± 0.17 t/s`** | **`+43.24%`** | `improved` |
| **Vulkan/RADV (`Mesa 26.1.6`)** | `pp512` | `2613.73 ± 7.92 t/s` | `2609.11 ± 18.52 t/s` | `-0.18%` | `within_noise` |
| **Vulkan/RADV (`Mesa 26.1.6`)** | `tg128` | `56.48 ± 0.07 t/s` | **`57.58 ± 0.06 t/s`** | **`+1.95%`** | `improved` |

## 3. BORE scheduler isolation: +1.95% on Vulkan, neutral on HIP

Isolated `kernel.sched_bore=0` vs. `1` on identical `7.2.15-93-smoothkernel`, binaries, and model (`r=5`, `--require-idle`).

| Backend | Test | BORE Off (`0`) | BORE On (`1`) | Delta | Verdict (`2.0σ`) |
|---|---|---:|---:|---:|---|
| **HIP** | `pp512` | `2554.32 ± 64.15 t/s` | `2478.45 ± 70.55 t/s` | `-2.97%` | `within_noise` |
| **HIP** | `tg128` | `67.15 ± 0.16 t/s` | `67.22 ± 0.17 t/s` | `+0.11%` | `within_noise` |
| **Vulkan/RADV** | `pp512` | `2578.20 ± 54.28 t/s` | `2609.11 ± 18.52 t/s` | `+1.20%` | `within_noise` |
| **Vulkan/RADV** | `tg128` | `56.48 ± 0.04 t/s` | **`57.58 ± 0.06 t/s`** | **`+1.95%`** | `improved` |

The entire `+1.95%` Vulkan `tg128` gain over stock Debian comes from BORE (`sched_bore=1`). The `+43.24%` HIP gain comes from the Linux `7.2` `amdgpu`/KFD stack and `HZ=1000` preemption. BTF and `sched_ext` stay disabled in production SmoothKernel.

## 4. Correctness, determinism, and thermal stability: zero excursions

- **3-repeat greedy determinism (`--temp 0 --seed 42`):** HIP passes (`sha256: 7d9033a1…`) and Vulkan/RADV passes (`sha256: f5369762…`). CPU fallback (`-ngl 0 -t 32`) verified (`pp64=32.63 t/s`, `tg16=15.46 t/s`).
- **Sustained thermal monitor (`smoothllm-bench monitor --interval 1.0 --max-temp-c 95`, HIP `r=8`):** **0 excursions**. GPU junction max **50.0 C**, edge max **42.0 C**, memory max **57.0 C**, CPU `Tctl` max **50.1 C**. GPU PPT mean **105.06 W**, max **187.0 W**.

## 5. Upstream vLLM (`0.35.0`, ROCm `tp=2`): 100% pass across `c=1/4/16`

Unmodified `vllm 0.35.0+rocm101` (`torch 2.13.0+rocm10.1.0`) serving `Qwen/Qwen2.5-1.5B-Instruct` (`--tensor-parallel-size 2`) via `scripts/qualify-vllm-rocm.sh`. Live `/proc/<pid>/maps` ABI audit passed (**273** mapped DSOs, `rocm_generations: ["amd-rocm-10.2"]`).

| Scenario | Requests (OK) | Throughput | TTFT `p50` | ITL `p50` | ITL `p99` |
|---|---:|---:|---:|---:|---:|
| `interactive_c1` (`c=1`) | `10 / 10` | `4.63 req/s` | `13.4 ms` | `3.19 ms` | `3.93 ms` |
| `moderate_c4` (`c=4`) | `16 / 16` | `8.97 req/s` | `18.6 ms` | `3.93 ms` | `7.37 ms` |
| `concurrent_c16` (`c=16`) | `32 / 32` | **`42.41 req/s`** | `33.5 ms` | `5.27 ms` | `6.28 ms` |

## 6. System tuning A/B: `iommu=pt` and `DPM=auto` win on TP=2 serving

- **TuneD baseline A/B (`7.2.15-93`, HIP `r=5`):** `smoothllm-performance` (`67.22 ± 0.17 t/s`) beat `smoothllm-general` (`66.42 ± 0.26 t/s`) by **+1.21%** (`improved`); `smoothllm-efficiency` (`67.06 ± 0.46 t/s`) was within noise.
- **`amdgpu` `DPM=high` vs. `DPM=auto + COMPUTE`:** On layer-split `llama.cpp`, `DPM=high` prevented idle-peer MCLK drops and lifted HIP `tg128` by **+10.57%** (`67.22` to **74.33 t/s** on `7.2.15`; `69.07` to **74.29 t/s** on `7.4-rc6`) and Vulkan/RADV `tg128` by **+60.2%** (`56.68` to **90.78 ± 0.15 t/s**, `pp512` **3188.46 ± 17.77 t/s** on `7.4-rc6`). On lockstep `tp=2` Radiance, both GPUs stay busy (MCLK pinned at `1249 MHz`), and `DPM=high` capped dynamic SCLK boost by **-8.4%** (`296.2` vs. **323.4 chunks/s** at `c=8`). `smoothllm-performance/script.sh` keeps `5 COMPUTE` with `DPM=auto`, and `execute_suspend_with_hooks()` now runs `tuned-adm off` before `tuned-adm profile <active>` on S3 resume so `script.sh start` actually re-executes after wake.
- **IOMMU passthrough (`iommu=pt`) & PCIe x8 bottleneck root-cause:** `GPU0 -> GPU1` D2D rose from `13.25` to **14.22 GB/s** (**+7.3%**); `Host(pinned) -> GPU0` H2D rose from `13.06` to **14.01 GB/s** (**+7.3%**). Radiance `tp=2` throughput rose **+6.8% to +9.4%** (`c=1` `78.85`, `c=4` `219.09`, `c=8` `317.23 chunks/s`), TTFT/ITL dropped **-7.2% to -9.2%**, and `llama-bench` HIP `tg128` reached **75.02 t/s**. Shipped in `iso/hooks/configure.sh`. Follow-up `lspci -vv` + per-GPU `torch` bandwidth audit on `.252` showed `Host(pinned) -> GPU1` (`0000:20:03.1`, PCIe 4.0 `x16`) reaches **23.95 GB/s**, whereas GPU0 (`0000:00:01.1`, `LnkCap x16`) trained at **`Width x8 (downgraded)`**, capping GPU0 H2D at **12.54 GB/s** and `GPU0 <-> GPU1` D2D at **14.09 / 14.19 GB/s** (hardware/BIOS slot fix pending).
- **CPU C-state cap (`force_latency=10` in `smoothllm-performance`):** Cut Radiance `c=8` TTFT `p50` by **-6.3%** (`76.92` to **72.08 ms**) with zero regression on `c=1`/`c=4`.
- **Tested and kept default (within noise or regressed):**
  - **Dynamic preemption (`preempt=full` vs. `lazy`):** `2984.89` vs. `2984.27 t/s` `pp512`, `68.30` vs. `68.15 t/s` `tg128` (`-0.21%`).
  - **Optane 960 GB cold read-ahead (`512` / `4096` / `16384 KiB`, `20.27 GiB` shard):** All three hit **2.53 GiB/s** (`8.01 s`).
  - **Hybrid & CPU-only THP A/B (`madvise` vs. `always`):** Hybrid `Q8_0` (`-ngl 32 -t 32`): `madvise` `38.63 ± 0.18` vs. `always` `38.53 ± 0.32 t/s`; hybrid `Q6_K` (`-ngl 20 -t 32`): `26.11` vs. `26.20 t/s` (`tg64`); CPU-only `build-cpu-dl` (`-ngl 0 -t 32`): `madvise` `128.24` / `17.75` vs. `always` `126.98` / `17.57 t/s` (`-1.0%`). Kept `madvise`.
  - **`net1` 10GbE coalescing over LAN (`112/510us` vs. `16/16us`):** `ttft_p50` `29.79` vs. `29.77 ms`, `itl_p50` `14.21` vs. `14.22 ms`. Kept driver default.
  - **Tighter C-state cap (`cpu_dma_latency=0`) & single-CCX pinning (`taskset -c 0-3`) on `7.4-rc6` (`DPM=high`):** `cpu_dma_latency=0` slightly regressed `tg128` (`74.11` vs. `74.29` HIP, `90.28` vs. `90.78` Vulkan); `taskset -c 0-3` was flat on `tg128` (`74.38` HIP, `90.72` Vulkan) and regressed Vulkan `pp512` by `-2.4%` (`3110.57` vs. `3188.46 t/s`). Kept `force_latency=10` unpinned.
  - **Alternative `amdgpu` DPM / HSA / RADV knobs on `7.4-rc6` (`DPM=high` baseline):** `DPM=profile_peak` tied/slightly slower (`74.36` HIP / `90.53` Vulkan); `DPM=manual` + `COMPUTE` + max `mclk`/`fclk` regressed Vulkan `tg128` by `-21.8%` (`71.01 t/s`); `HSA_ENABLE_SDMA=0` regressed HIP `tg128` (`73.83 t/s`, `-0.6%`); `HSA_FORCE_FINE_GRAIN_PCIE=1` was noise (`74.18 t/s`); `RADV_PERFTEST=cswave32` regressed Vulkan (`pp512` `3114.53`, `-2.3%`; `tg128` `90.38`, `-0.4%`).
  - **Per-service allocator A/B on `radiance.service` (`7.4-rc6-bore-thinlto`):** `glibc` (`c1` `79.08`, `c4` `218.64`, `c8` `322.18 ch/s`) vs. `libmimalloc.so.3` (`78.86` / `218.45` / `323.42 ch/s`, within noise) vs. `libjemalloc.so.2` (`78.89` / `218.02` / `316.93 ch/s`, `-1.6%` at `c8`). Kept `glibc`.
  - **`amdgpu.vm_fragment_size=9` boot-time A/B (`7.4-rc6-bore-thinlto`):** Regressed HIP `tg128` (`74.00 ± 0.06` vs. `74.29 ± 0.13 t/s`, `-0.4%`) and Vulkan `tg128` (`89.58 ± 0.16` vs. `90.78 ± 0.15 t/s`, `-1.3%`); Radiance `c1`/`c4`/`c8` was within noise (`79.18` / `219.10` / `324.30 ch/s`). Reverted to driver default (`-1`).

## 7. Radiance `8x128k` serving (`qwen4-iq6r`): 686.7 tok/s across 8 slots

Model: `qwen4-35b-a3b-iq6r-long-mtp.rad` (`tp=2`, `p2p=on`, `kv-cache-dtype=i8`, `max-model-len=131072`, `max-num-seqs=8`, `num-speculative-tokens=6`). True steady-state `completion_tokens/sec` measured with `max_tokens=512` and unique prompts (`2.34–2.50 tok/chunk` under MTP).

| Concurrency | Old Baseline (`7.2.15-93`, `Translated`, `DPM=high`) | `7.2.15` `native-thinlto` (`iommu=pt`, `DPM=auto`) | `7.4-rc6` Build A (GCC, BORE=0) | **`7.4-rc6` + BORE + ThinLTO (`X86_NATIVE_CPU`)** |
|---|---:|---:|---:|---:|
| **`c=1` `tok/s` (per slot)** | ~`177` (`72.6 ch/s`) | `193.2` (`78.9 ch/s`) | `193.6` (`79.0 ch/s`) | **`194.1 tok/s`** (`79.3 ch/s`) |
| **`c=1` ITL `p50` / `p99`** | `13.11` / `14.58 ms` | `12.05` / `13.41 ms` | `12.00` / `13.37 ms` | **`11.98` / `13.30 ms`** |
| **`c=2` `tok/s` (agg / slot)** | n/a | `309.6` / `163.2` | `307.0` / `165.4` | **`312.6` / `164.8 tok/s`** |
| **`c=4` `tok/s` (agg / slot)** | ~`438` (`200.2 ch/s`) | `483.5` / `131.5` | **`495.6` / `134.3`** | `486.6` / `132.3 tok/s` |
| **`c=8` `tok/s` (agg / slot)** | ~`625` (`297.1 ch/s`) | `680.4` / `94.9` | `664.6` / `95.6` | **`686.7` / `98.5 tok/s`** |
| **`c=8` TTFT `p50`** | `76.92 ms` | `67.56 ms` | `70.23 ms` | **`66.09 ms`** (`-14.1%`) |

On `c=8` with ~2k-token prompts (`8/8` concurrent), `7.2.15 native-thinlto` + `iommu=pt` + `DPM=auto` sustained **288.41 chunks/s** (`5.962 req/s`, TTFT `197.85 ms`, ITL `23.23 ms` `p50`).

- **Upstream engine updates & tuning on `.252` (`7.4-rc6-bore-thinlto`, `ROCm 10.2.0-2`, `Mesa 26.1.6-1~bpo13+1`):**
  - **Radiance `2.9.0` (`acd9098`, updated `libr3d` `gfx1100` kernels + `aql.cpp`):** Lifted `c=8` throughput from `322.18` (`2.8.0`) to **327.73 ch/s** (**+1.7%**), request rate from `5.90` to **6.25 req/s** (**+5.9%**), and `ttft_p50` to **66.69 ms** (`c=1` `79.11 ch/s`, `c=4` `217.68 ch/s` / `49.88 ms` TTFT).
  - **Radiance `rad-tune` (`30` tuned `gfx1100` kernel rows for `tp=2`, `i8` KV):** Lifted `c=1` from `79.11` to **83.92 ch/s** (**+6.1%**, `ttft_p50` `26.78 ms`, `itl_p50` `11.60 ms`, `itl_p99` `12.86 ms`), `c=4` from `217.68` to **230.84 ch/s** (**+6.0%**, `req/s` `4.01` to **4.29**, `itl_p50` `16.00 ms`), and `c=8` to **328.36 ch/s** (`itl_p50` **22.22 ms**, `itl_p99` `42.83 ms`). Live `rocm-smi` under `c=8` confirmed both GPUs boost to **3049–3093 MHz** SCLK and **1249 MHz** MCLK at **275–293 W** (below the **327 W** stock cap, not power-throttled).
  - **`llama.cpp` `7bc9394` (`build-vulkan`, includes `2fff9e6` `RMS_NORM_MUL_ROPE` in-place write):** Lifted Vulkan `tg128` (`DPM=high`) from `90.78 ± 0.15` to **91.29 ± 0.16 t/s** (**+0.56%**). `build-hip` (`GGML_HIP_GRAPHS=ON`, `GGML_HIP_MMQ_MFMA=ON`, `GGML_CUDA_FA=ON`) with `-fa 1` reached `74.31 ± 0.04 t/s` (`+0.5%` over `-fa 0` `73.96 t/s`), while `-sm row` is unsupported on `qwen4exp` ROCm (`device ROCm0 does not support split buffers`).

## 8. Experimental Linux `7.4-rc6` (`llama-bench` on `DPM=auto`)

Built strictly via SmoothKernel `VARIANT=` isolation (`no metapackages`, production `7.2.15` untouched so SmoothRouter and SmoothNAS do not ingest `7.4-rc6`). Full patch audit in [LINUX-7.4-INTEGRATION.md](LINUX-7.4-INTEGRATION.md).

- **Build A (`VARIANT=rc6-upstream`, GCC, `BORE=0`, unpatched):** HIP `pp512` `2483.54 ± 68.56 t/s`, `tg128` `75.08 ± 0.91 t/s` (warm MCLK); Vulkan `pp512` `2605.02 ± 19.63 t/s`, `tg128` `56.29 ± 0.08 t/s`; P2P `14.22 GB/s` / H2D `14.01 GB/s`.
- **Full 7.2-to-7.4 stack (`VARIANT=rc6-bore-thinlto`, Clang 19 + ThinLTO + `X86_NATIVE_CPU` + BORE + all 9 patches):** HIP `pp512` **2568.15 ± 57.40 t/s**, `tg128` `68.87 ± 0.18 t/s` (`+2.45%` over `7.2.15` `DPM=auto`); Vulkan `pp512` **2648.97 ± 23.43 t/s** (`+1.7%` vs. BORE=0), `tg128` `56.59 ± 0.06 t/s`.

## 9. Userspace CPU dispatch: `GGML_BACKEND_DL` delivers 2.45x AMD, 5.42x Intel

Debian 13 glibc `2.41` natively resolves `glibc-hwcaps/x86-64-v3` without `LD_PRELOAD`. Upstream `llama.cpp` runtime dispatch (`-DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON -DGGML_NATIVE=OFF`) achieves the full speedup with zero Debian library forks:

- **AMD Threadripper 3970X (`Q6_K`, `-p 64 -n 16 -r 3 -t 32`, auto-dispatched `haswell`):** `pp64` `51.98` to **127.09 ± 1.62 t/s** (**+144.52%** / `2.45x`); `tg16` `16.78` to **17.56 ± 0.06 t/s** (**+4.67%**).
- **Intel Core i7-14700K (8-vCPU PVE LXC, `qwen2.5-0.5b-q4_k_m`, `-p 512 -n 128 -r 3 -t 8`, auto-dispatched `alderlake` with AVX-VNNI):** `pp512` `44.91` to **243.52 ± 4.22 t/s** (**+442.2%** / `5.42x`); `tg128` `27.90` to **63.20 ± 0.36 t/s** (**+126.5%** / `2.27x`).

## 10. Proxmox LXC candidate qualification: RTX 5080 and Intel UHD 770

Executed in a temporary Debian 13 LXC on `.253` (`7.0.14-30-pve`, host NVIDIA driver `620.70.10`) using `qwen2.5-0.5b-instruct-q4_k_m.gguf` (`462.96 MiB`, `-p 512 -n 128 -r 5 -ngl 99`). Because these runs are LXC-virtualized rather than bare-metal SmoothKernel boots, `0.3-rtx5080-cuda` and `0.4-intel-sycl-vulkan` remain `experimental` ([SCOPE.md](SCOPE.md#support-tiers)).

- **NVIDIA APT pin policy verified live:** `cuda`, `cuda-drivers`, and `nvidia-kernel-dkms` resolved to `Candidate: (none)` (`-1`); `nvidia-kernel-open-dkms` (`620.70.10-1`) and `cuda-toolkit-13-5` (`13.5.1-1`) pinned at `900`.

| Device and Stack | `pp512` | `tg128` | ABI Audit (`ldd`) | 3x Greedy Determinism |
|---|---:|---:|---|---|
| **NVIDIA RTX 5080** (`sm_120`, CC `12.0`, CUDA `13.5.79`, driver `620.70.10`) | `62396.97 ± 11539.43 t/s` | **`935.51 ± 2.56 t/s`** | **PASS** (`0` missing) | **PASS** (`40fd5ef6…`) |
| **Intel UHD 770** (RPL-S `0x8086:0xa780`, Mesa `26.1.6-1~bpo13+1` ANV `1.4.354`) | `788.93 ± 0.80 t/s` | **`37.77 ± 0.11 t/s`** | **PASS** (`0` missing) | **PASS** (`40fd5ef6…`) |

NVIDIA RTX 5080 (CUDA `13.5` `sm_120`) and Intel UHD 770 (Mesa `26.1.6` ANV Vulkan) produced the identical SHA-256 (`40fd5ef62529430475218330fc432c746ce2b62bf86dea5a1deebc5f079f4691`) across all 3 repeats each.

## 11. Power management and rollback verification

- **Idle sleep and wake-on-demand:** Verified repeated end-to-end cycles (`smoothllm-sleepd` arms WoL -> stops `radiance.service` -> S3 suspend `rc=0` -> `smoothllm-wake` on LXC `123` wakes `net2` -> re-arms WoL + re-applies TuneD -> restarts `radiance.service`).
- **Rollback:** Last-known-good snapshot recorded at `/var/lib/smoothllm/snapshots/last-known-good.json`; `grub-reboot` verified across `6.12.121`, `7.2.15-93`, `7.2.15-93-native-thinlto`, and `7.4-rc6`.
