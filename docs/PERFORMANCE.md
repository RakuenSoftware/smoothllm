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

## Aimee, aimee-native, and Smoothinfer tuning (2026-12-27)

SmoothLLM pins the current `aimee`, `aimee-native`, and `Smoothinfer` commits and ships OS and service defaults for that three-process stack. Direct inference listens on `:8000`; `aimee-native` listens on `:8001`. Bare-metal tok/s sweeps for Smoothinfer on `.252` are still pending. Local host microbenchmarks already confirmed **7.30x** faster `StateStore` reads (`0.016 ms` vs. `0.120 ms` per op) and **0.29 ms** p50 keep-alive latency over `AF_UNIX`.

- **Pinned builds and compiler flags:** `aimee` (`c3686eaf4`) builds with C `-O2 -g0` parallel LTO, Release `libaimee-client.so`, and stripped Go binaries (`-trimpath -buildvcs=false -ldflags="-s -w"`). `aimee-native` (`3c27be2`) builds with fat LTO and `panic=abort`, covering 8 canonical models, `serve-smoothinfer` 3-slot banks, and async `:8001` ingestion. `Smoothinfer` (`f93a75d`) builds with `-O3 -DNDEBUG` and `CMAKE_INTERPROCEDURAL_OPTIMIZATION=ON` into 7 backend packages (`base`, `vulkan`, `hip`, `cuda`, `xdna`, `xpu`, `intel-npu`).
- **Gateway, wake proxy, and state hot path:** `smoothllm-gateway` pools persistent `AF_UNIX` sockets to Smoothinfer's `--unix-socket`, routes through `aimee-native` (`:8001`) fail-closed when enabled, and accepts `64 MiB` or chunked bodies across OpenAI `/v1/*` and Anthropic `/v1/messages`. `smoothllm-wake` sets `TCP_NODELAY=1` and `SO_KEEPALIVE=1` on both stream ends to avoid Nagle stalls on SSE tokens. `StateStore` keeps one inode-checked SQLite WAL connection open with `synchronous=NORMAL`, `temp_store=MEMORY`, `cache_size=-16000`, and `mmap_size=67108864`.
- **Nginx reverse proxy:** Both `packaging/nginx/smoothllm-admin.conf` and `docker/nginx-container.conf` pool `keepalive 32` with `tcp_nodelay on` and `proxy_socket_keepalive on` to `smoothllm_aimee_web`, cache TLS sessions (`shared:SSL:10m`, `ssl_session_tickets off`), raise `client_max_body_size` to `64m`, and keep client connections open for `120s` / `10000` requests.
- **Async `:8001` conversation ingestion:** `aimee-native` (`--ingest-conversations`, `AIMEE_NATIVE_INGEST_CONVERSATIONS=1`) captures completed SSE, hybrid tool-loop, and JSON turns on a bounded background queue (`try_send`, never blocking token output). Each turn posts to `POST /v1/sessions/record_transcript` and `POST /v1/memory/store` (`store=user`) with deterministic multi-turn `session_id` hashing, in-process deduplication, and `X-Aimee-Ingest: off` / `X-SmoothLLM-Skip-Ingest: 1` opt-out headers. `SYNTHESIS_ENDPOINT` points directly to `:8000` so background extraction cannot loop back through `:8001`.
- **Embedded Aimee boot and database defaults:** `smoothllm-aimee-configure` writes `/etc/postgresql/*/main/conf.d/90-smoothllm-aimee.conf` (`shared_buffers=512MB`, `work_mem=16MB`, `random_page_cost=1.1`, `effective_io_concurrency=200`, `jit=off`, `synchronous_commit=on`). Startup waits for PostgreSQL before sealing Vault roles (`_wait_for_local_postgres`) and waits for `aimee.sock` before starting `aimee-runtime-web` (`_wait_for_socket`). ISO hooks enable `postgresql.service`, pre-run `smoothllm-aimee-configure --apply --no-probe`, and register both `smoothinfer` (`:8001`) and `smoothinfer-direct` (`:8000`) in `models.json`.
- **Sysctl, TuneD, udev, systemd, and kernel fragment:** `packaging/sysctl/98-smoothllm-inference.conf` sets `vm.max_map_count=1048576`, `vm.vfs_cache_pressure=50`, `vm.dirty_background_ratio=5`/`vm.dirty_ratio=15`, `net.core.somaxconn=4096`, `net.unix.max_dgram_qlen=512`, 16 MiB socket buffers, `tcp_slow_start_after_idle=0`, `tcp_tw_reuse=1`, `tcp_fastopen=3`, `fs.inotify.max_user_watches=524288`, and `fs.aio-max-nr=1048576`. `smoothllm-performance` adds reversible `kernel.numa_balancing=0`, `kernel.sched_autogroup_enabled=0`, `vm.compaction_proactiveness=0`, `vm.stat_interval=10`, and PCIe runtime PM `power/control=on` on DRM and accel nodes. Udev grants `render` group access to `/dev/accel/accel*` and sets NVMe `queue/scheduler="none"` without touching `read_ahead_kb`. Systemd units set `GOGC=200`, `GOMEMLIMIT=1GiB`, `LimitNOFILE=65536`, `LimitMEMLOCK=infinity`, and explicit `OOMScoreAdjust`/`CPUWeight`/`Nice=-5`. `packaging/kernel/smoothllm-inference.fragment` enables `DRM_ACCEL`, `AMDXDNA`, `IVPU`, and opt-in `madvise` shmem/tmpfs hugepages.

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
