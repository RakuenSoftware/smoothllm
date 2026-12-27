# Performance design and settled findings

SmoothLLM optimizes the operating system so unmodified inference applications ([targets](SCOPE.md#application-targets)) run faster without custom adapters. Every default must survive controlled bare-metal measurement ([evidence standard](SCOPE.md#evidence-standard)).

## Settled measurements (2026-12-20)

All figures below come from controlled bare-metal runs on `.252` (Threadripper 3970X, 256 GiB DDR4, 2x RX 7900 XTX) and Debian 13 Proxmox LXC runs on `.253` (i7-14700K, UHD 770, RTX 5080). Full tables live in [BENCHMARK-RESULTS-0.1.md](BENCHMARK-RESULTS-0.1.md).

- **Shipped defaults (measured win):**
  - **SmoothKernel `7.2.15-93` over Debian 13 `6.12.121`:** **+43.24%** HIP `tg128` (`67.22` vs. `46.93 t/s`) and **+1.95%** Vulkan/RADV `tg128` (`57.58` vs. `56.48 t/s`).
  - **BORE scheduler (`sched_bore=1`):** **+1.95%** Vulkan/RADV `tg128`, neutral on HIP.
  - **IOMMU passthrough (`iommu=pt`):** **+6.8% to +9.4%** Radiance `tp=2` throughput, **-7.2% to -9.2%** TTFT/ITL latency, and **+7.3%** P2P/H2D bandwidth (`14.22` / `14.01 GB/s`). Shipped in `iso/hooks/configure.sh`.
  - **`amdgpu` `COMPUTE` + `DPM=auto` (`smoothllm-performance`):** Preserves dynamic SCLK boost on lockstep `tp=2` Radiance (**+8.4%** over `DPM=high`, reaching **680.4 tok/s** at `c=8`), re-applied on S3 resume.
  - **CPU C-state cap (`force_latency=10` in `smoothllm-performance`):** **-6.3%** `c=8` TTFT `p50` (`76.92` to `72.08 ms`), neutral on `c=1`/`c=4`. Kept out of `smoothllm-general` and `smoothllm-efficiency` to preserve idle C6 power savings.
  - **Portable runtime CPU ISA dispatch (`GGML_BACKEND_DL`):** **+144.5%** AMD `pp64` and **+442.2%** (`5.42x`) Intel i7-14700K `pp512` with zero Debian library forks.
  - **Configurable N-bank host RAM striping (`smoothllm.ram_banks`, default `16`):** Wired into all three adapters with unit-scoped `SMOOTHLLM_RAM_BANKS`, `SMOOTHLLM_RAM_WORKERS`, `OMP_PROC_BIND=spread`, and `OMP_PLACES=cores`. On `.252` (Threadripper 3970X, 8 L3 CCXs, 256 GiB quad-channel DDR4-3600, 2 GiB working set, 5 repeats), 16 banks + 8 CCX-spread threads + `1024 B` `_MM_HINT_NTA` read reached **86.06 GB/s** median (**+22.7%** over **70.13 GB/s** close-packed) and non-temporal copy reached **87.22 GB/s** ([CPU-TOPOLOGY-RESEARCH.md](CPU-TOPOLOGY-RESEARCH.md)).
  - **Experimental `VARIANT=native-thinlto` and `7.4-rc6` + BORE + ThinLTO:** Up to **686.7 tok/s** (`98.5 tok/s` per slot) at `c=8` and **194.1 tok/s** (`11.98 ms` ITL `p50`) at `c=1`.
- **Kept default (within noise or unnecessary overhead):**
  - **`preempt=lazy` vs. `preempt=full`:** `-0.21%` `tg128` (noise). Kept `preempt=full`.
  - **THP `always` vs. `madvise` on 55.86 GiB hybrid offload:** `-0.26%` `tg128` (noise). Kept `madvise` to avoid `khugepaged` compaction spikes.
  - **`net1` 10GbE low-latency coalescing (`16us` vs. `112/510us`):** `0.01 ms` delta (noise). Kept driver default.
  - **Optane cold read-ahead (`512` / `4096` / `16384 KiB`):** All three saturate `2.53 GiB/s`.
  - **BTF and `sched_ext`:** Kept disabled in production SmoothKernel.

## Integrated Aimee, aimee-native, and Smoothinfer OS/kernel tuning (2026-12-27)

- **Pinned upstream stack & compiler optimization:** `aimee` (`c3686eaf4`, C `-O2 -g0` parallel LTO + stripped Go binaries `-trimpath -buildvcs=false -ldflags="-s -w"` + Release `libaimee-client.so`), `aimee-native` (`3c27be2`, fat-LTO `panic=abort`, canonical models incl. Muse Glimmer 1.5 30B & NemoChonk Nano 95B, `serve-smoothinfer` true 3-slot native banks + async `:8001` conversation ingestion on `:8001`), and `Smoothinfer` (`f93a75d`, `-O3 -DNDEBUG` + CMake LTO `CMAKE_INTERPROCEDURAL_OPTIMIZATION=ON`, 7 universal formats, multi-ISA HIP/Vulkan/CUDA/XDNA/XPU/Intel-NPU split packages, NVFP4 KV cache, direct serving on `:8000` + zero-TCP `--unix-socket` IPC).
- **Zero-TCP IPC, streaming & reverse-proxy hot path:**
  - `smoothllm-gateway`: pools persistent `AF_UNIX` connections to Smoothinfer's `--unix-socket` (and serves Anthropic `/v1/messages` alongside OpenAI `/v1/*`) while preserving fail-closed routing through `aimee-native` (`:8001`) whenever enabled; supports `64 MiB` request bodies and `Transfer-Encoding: chunked` request streams with `16 KiB` streaming chunks.
  - `smoothllm-wake`: enables `TCP_NODELAY=1` and `SO_KEEPALIVE=1` on both client and target streaming sockets to prevent Nagle-delayed SSE token flushes.
  - `smoothllm-state` (`StateStore`): maintains a persistent inode-verified SQLite WAL connection with `synchronous=NORMAL`, `temp_store=MEMORY`, `cache_size=-16000`, and `mmap_size=67108864` instead of opening/closing per transaction.
  - Both bare-metal (`packaging/nginx/smoothllm-admin.conf`) and container (`docker/nginx-container.conf`) nginx templates pool `keepalive 32` + `tcp_nodelay on` + `proxy_socket_keepalive on` to Embedded Aimee (`smoothllm_aimee_web`), enable `ssl_session_cache shared:SSL:10m` (`ssl_session_tickets off`), raise `client_max_body_size 64m`, and set `keepalive_timeout 120s` / `keepalive_requests 10000`.
- **Zero-latency `:8001` conversation ingestion into Embedded Aimee:** `aimee-native` (`:8001`, `--ingest-conversations` / `AIMEE_NATIVE_INGEST_CONVERSATIONS=1`) captures completed streaming SSE, hybrid CLI tool-loop, and non-streaming JSON turns off the hot path via a bounded non-blocking background queue (`POST /v1/sessions/record_transcript` + `POST /v1/memory/store` with `store=user`, deterministic multi-turn `session_id` derivation, in-process deduplication, and `X-Aimee-Ingest: off` / `X-SmoothLLM-Skip-Ingest: 1` bypass headers). `SYNTHESIS_ENDPOINT` routes directly to `:8000` so background extraction never loops back through `:8001`.
- **Embedded Aimee default-install smoothness & DB tuning:**
  - `smoothllm-aimee-configure` installs `/etc/postgresql/*/main/conf.d/90-smoothllm-aimee.conf` (`shared_buffers=512MB`, `work_mem=16MB`, `random_page_cost=1.1`, `effective_io_concurrency=200`, `jit=off`, `synchronous_commit=on`) for fast NVMe OLTP + pgvector without relaxing crash durability.
  - Boot-time readiness barriers wait for PostgreSQL before sealing Vault credentials (`_wait_for_local_postgres`) and wait for `aimee-server`'s local UDS socket before starting `aimee-runtime-web` (`_wait_for_socket`); `iso/post-install.sh` and `iso/hooks/configure.sh` enable `postgresql.service` and pre-run `smoothllm-aimee-configure --apply --no-probe`.
  - Embedded `models.json` automatically registers both `smoothinfer` (`:8001` 3-slot `aimee-native` bridge when active) and `smoothinfer-direct` (`:8000`) alongside `smooth-radiance`.
- **OS & kernel tuning for the 3-program workload:**
  - `packaging/sysctl/98-smoothllm-inference.conf`: raises `vm.max_map_count=1048576` (multi-shard model mmaps + DMA-BUF + `aims-db`), tunes `vm.vfs_cache_pressure=50`, `vm.dirty_background_ratio=5`/`vm.dirty_ratio=15`, `net.core.somaxconn=4096`, `net.unix.max_dgram_qlen=512`, `net.ipv4.tcp_slow_start_after_idle=0`, `tcp_tw_reuse=1`, `tcp_fastopen=3`, 16 MiB socket buffers, `fs.inotify.max_user_watches=524288`, and `fs.aio-max-nr=1048576`.
  - `packaging/tuned/profiles/smoothllm-performance/tuned.conf` & `script.sh`: adds reversible `kernel.numa_balancing=0`, `kernel.sched_autogroup_enabled=0`, `vm.compaction_proactiveness=0`, `vm.stat_interval=10`, and reversible PCIe runtime PM `power/control=on` across `/sys/class/drm/card*` and `/sys/class/accel/accel*` to avoid D3hot cold-wake spikes (all guardrails intact).
  - `packaging/udev/70-smoothllm-compute.rules` & `72-smoothllm-nvme.rules`: grants `render` group least-privilege access to `/dev/accel/accel*` (AMD XDNA / Intel NPU for Smoothinfer `--npu-hybrid`) and sets NVMe `queue/scheduler="none"` without blanket `read_ahead_kb` overrides.
  - Systemd service tuning: `GOGC=200` + `GOMEMLIMIT=1GiB` + `LimitNOFILE=65536` + `OOMScoreAdjust`/`CPUWeight`/`IOWeight`/`Nice=-5` across `smoothinfer`, `aimee-native-smoothinfer`, `smoothllm-aimee-server`, `smoothllm-aimee-native@`, `smoothllm-deploy@`, and `smoothllm-gateway`.
  - SmoothKernel config fragment (`packaging/kernel/smoothllm-inference.fragment`): enables `CONFIG_DRM_ACCEL=y`, `CONFIG_DRM_ACCEL_AMDXDNA=m`, `CONFIG_DRM_ACCEL_IVPU=m`, opt-in `TRANSPARENT_HUGEPAGE_SHMEM/TMPFS_HUGE_ADVISE=y`, and `HUGETLB_PAGE_OPTIMIZE_VMEMMAP_DEFAULT_ON=y`.

## Shared kernel scope

SmoothKernel supplies BORE, dynamic preemption, `HZ=1000`, NUMA, THP, HMM, KFD, IOMMU, DMA-BUF, and PSI. Compiler and microarchitecture experiments (Clang ThinLTO, `CONFIG_X86_NATIVE_CPU=y`, Linux `7.4-rc6`) run strictly as `VARIANT=` builds before any shared kernel promotion.

## Userspace and system policy

- **Prefer runtime ISA dispatch over distro forks:** `GGML_BACKEND_DL` gives the full AVX2/FMA/AVX-VNNI speedup on both AMD and Intel without replacing Debian's `glibc` or `libstdc++`. System `glibc-hwcaps/x86-64-v3` remains verified for shared math libraries.
- **Keep profiles bounded and reversible:** `smoothllm-general`, `smoothllm-performance`, and `smoothllm-efficiency` change OS-level settings only. They never rewrite engine configs or tensor placement.

## Open research levers

See the [inference performance experiment plan](PERFORMANCE-PLAN.md) for the next benchmark, GPU power and PCIe tests.

- **Intel hybrid P-core vs. E-core scheduling (settled 2026-12-12):** Unpinned `-t 16` beat static P-core `taskset` pinning by **+44.6%** on `pp128` (`212.96` vs. `147.32 t/s`) on Intel i7-14700K ([PERFORMANCE-PLAN.md](PERFORMANCE-PLAN.md#6-execution-status-and-verified-results-2026-12-12)). Do not force P-core affinity.
- **Multi-OS controlled baseline (`compare-os`):** Measure SmoothLLM against Ubuntu 24.04 LTS and CachyOS on identical bare metal.
- **Kernel PGO (AutoFDO / Propeller):** Requires a Zen 4/5 or Intel profiling host with branch sampling ([KERNEL-PROFILE-TRAINING](KERNEL-PROFILE-TRAINING.md)).
