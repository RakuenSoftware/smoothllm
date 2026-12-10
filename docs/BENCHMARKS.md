# Benchmark and release qualification methodology

The core question is whether an unmodified inference engine runs better on SmoothLLM than on stock Debian, Ubuntu, or CachyOS. No tuning ships without a reproducible physical measurement that beats run-to-run variance.

```mermaid
flowchart LR
    Idle["1. Idle Check (--require-idle)"] --> Det["2. 3x Greedy Determinism (--temp 0 --seed 42)"]
    Det --> Run["3. Matched A/B Run (llama-bench / serve)"]
    Run --> Gate["4. 2.0 sigma Variance Gate (compare)"]
    Gate --> Therm["5. Sustained Thermal & Power Monitor"]
    Therm --> Pub["6. Publish Manifest + Raw JSON"]
```

## Baselines and controls

Compare Debian 13, Ubuntu, CachyOS, and SmoothLLM on identical physical hardware. Hold binaries (where ABI permits), model SHA-256, quantization, context length, prompts, output length, batch size, concurrency, placement flags, firmware, clocks, and power caps fixed. Record any unavoidable driver or runtime delta in the runtime manifest.

Isolate one variable per test: BORE on vs. off, `iommu=pt` vs. `Translated`, TuneD profiles, kernel compiler variants, and userspace ISA dispatch. Optimized application builds are benchmarked as a separate run, never credited as an OS gain.

## Workloads and metrics

Cover CPU-only, GPU-resident, hybrid CPU+GPU offload, single- and multi-GPU, dense and MoE models, cold and warm loading, concurrent streaming serving, and sustained thermal load.

Record prompt and decode `tok/s`, time to first token (TTFT), `p50`/`p95`/`p99` inter-token latency (ITL), requests per second, load time, peak RAM/VRAM, P2P and H2D bandwidth, GPU power, and temperature. Always run warmup, report dispersion (`± σ`), and publish raw JSON alongside errors or out-of-memory events.

## Release gates

Every promoted tuple passes kernel boot, signed packages, hardware enumeration, ABI audit (`0` missing libraries, no mixed ROCm/CUDA generations), 3-repeat greedy determinism, sustained thermal stability, and verified last-known-good rollback. Shared SmoothKernel changes must also pass regression checks on SmoothNAS, SmoothRouter, SmoothHTPC, and SmoothDesktop.

## Published results

- [Bare-metal, LXC, and Linux 7.4-rc6 qualification results (2026-12-10)](BENCHMARK-RESULTS-0.1.md): Stock Debian 13 vs. SmoothKernel `7.2.15`, BORE isolation, TuneD and `DPM=auto + COMPUTE`, `iommu=pt`, `native-thinlto`, `7.4-rc6` + BORE, `vLLM 0.35.0`, Radiance `8x128k` `tok/s`, hybrid 56 GiB offload, and Proxmox LXC RTX 5080 / Intel UHD 770 / i7-14700K results.
