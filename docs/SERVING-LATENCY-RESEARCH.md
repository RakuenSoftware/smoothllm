# Serving latency and kernel noise

Multi-client LLM serving turns small kernel, scheduler, and PCIe delays into visible tail latency (`p99` TTFT and ITL). SmoothKernel enables `NO_HZ_FULL`, `RCU_NOCB_CPU`, `TCP_CONG_BBR` (default), `FQ`, `RPS`, `RFS_ACCEL`, `XPS`, and `NET_RX_BUSY_POLL`, while keeping `CPU_MITIGATIONS=y` and hardware watchdogs active.

## Settled serving measurements (2026-12-10, `.252`)

- **Transport vs. GPU decode:** On `net1` (`atlantic` 10GbE) over LAN (`.253` to `.252:8000`), lowering NIC interrupt coalescing from default (`rx=112us, tx=510us`) to `16/16us` changed `ttft_p50` by `0.02 ms` (`29.79` vs. `29.77 ms`) and `itl_p50` by `0.01 ms` (`14.21` vs. `14.22 ms`). The observed changes were too small to justify changing driver defaults.
- **What actually moves serving tail latency:**
  - **`iommu=pt`:** Cut Radiance `8x128k` `c=4` ITL `p99` by **-8.7%** (`37.21` to `33.99 ms`) and `c=8` TTFT `p99` by **-7.2%** (`89.91` to `83.48 ms`).
  - **`force_latency=10` (C-state cap):** Cut `c=8` TTFT `p50` by **-6.3%** (`76.92` to `72.08 ms`).
  - **`DPM=auto + COMPUTE`:** Avoided `DPM=high`'s `-8.4%` SCLK boost cap on lockstep `tp=2` Radiance.
  - **Experimental `7.4-rc6` + BORE + Clang ThinLTO + `X86_NATIVE_CPU`:** Reached **686.7 tok/s** (`98.5 tok/s` per slot) and **66.09 ms** TTFT `p50` at `c=8`, and **194.1 tok/s** with **11.98 ms** ITL `p50` at `c=1`.
- **Chunks vs. tokens:** Reasoning models emit `delta.reasoning_content` / `delta.reasoning` SSE chunks, and MTP speculative decoding averages `2.34–2.50 tokens/chunk`. `smoothllm-bench serve` parses both content and reasoning deltas, and reports chunks per second. The published Radiance token rates used `usage.completion_tokens` separately. The [serving client](../src/smoothllm/serving_bench.py) currently ignores usage-only events. See the [measurement plan](PERFORMANCE-PLAN.md#1-make-serving-results-reproducible).

## Remaining noise levers (untested)

- **Reversible `cpuset` partitions:** Prefer runtime `cpuset` isolation over boot-time `isolcpus` if high-concurrency contention emerges under background services.
- **WAN congestion control (BBR vs. CUBIC):** Relevant for remote clients over lossy links, not LAN loopback; test only under controlled RTT/loss emulation.
- **NAPI busy polling:** Opt-in per-socket only; never enable global `busy_poll` because it burns CPU and power on unrelated processes.

## Sources

- [Linux networking scaling](https://www.kernel.org/doc/html/latest/networking/scaling.html) and [NAPI](https://docs.kernel.org/7.2/networking/napi.html)
- [Linux kernel housekeeping](https://www.kernel.org/doc/html/latest/core-api/housekeeping.html)
- [Linux kernel parameters](https://www.kernel.org/doc/html/v6.17/admin-guide/kernel-parameters.html)
