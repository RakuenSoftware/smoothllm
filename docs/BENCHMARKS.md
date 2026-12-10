# Benchmark and release qualification

No performance claims until reproducible measurements exist. The primary question is whether an otherwise unmodified inference application runs better on SmoothLLM.

## Baselines

Compare Debian 13, vendor-supported Ubuntu, CachyOS and SmoothLLM on identical physical hardware. Use identical application binaries where ABI permits, model hashes, quantization, context, prompts, output lengths, batch, sampling, concurrency, placement flags, firmware, clocks, power limits and ambient conditions. Record unavoidable driver/runtime differences. Compare the [target applications](SCOPE.md#application-targets) where supported. Do not change application placement to manufacture OS gains.

Separate matched SmoothKernel BORE on/off tests, preemption/timer changes, individual sysctl policies, optimized library builds and full distribution comparisons. Optimized application binaries are a separate experimental arm, not an OS-only result.

## Workloads and metrics

CPU-only, GPU-resident, hybrid, single/multi-GPU, dense/MoE, short/long context, cold/warm model loading, interactive/concurrent serving, background contention and sustained thermal load. Use fixed seeds and validate output correctness. Measure prompt/generation tokens/sec, TTFT, p50/p95/p99 inter-token latency, request throughput, load time, peak RAM/VRAM, idle OS overhead, CPU scheduling delays, GPU idle time, transfer bandwidth, energy/token and thermal stability. Distinguish wall power from GPU-only power. Repeat with warmup, publish dispersion, raw data, errors and OOMs.

## Hardware

Candidate targets: AMD RX 7900 XTX single/dual, NVIDIA RTX 3090/4090, Intel Arc A770/B580, Core Ultra integrated GPU/hybrid CPU, Xeon AMX and AMD Ryzen AI. Qualify HIP, CUDA, SYCL, Vulkan and CPU separately; OpenVINO/NPU later. These are not certified hardware.

## Release gates

Build and boot shared kernel, signed DKMS, firmware, physical accelerator compute, correctness, regression, sustained load, multi-GPU and upgrade/rollback. Test normal upstream application installation and execution without SmoothLLM-specific adapters. Record exact compatibility tuples; set thresholds from baseline variance before promotion. Block correctness, security and reliability failures; retain recovery path and timely security updates. Test other Smooth flavors for shared kernel regressions.

Export reproducible commands, manifests and raw measurements; optionally display system diagnostics/results in the admin UI. No mandatory benchmark service.

## Published results

- [Milestone 0.1 / 0.2 Bare-Metal Qualification & A/B Results (2026-12-10)](BENCHMARK-RESULTS-0.1.md) — Stock Debian 13 (`6.12.121`) vs. SmoothKernel (`7.2.15-93`), TuneD profile A/B, HIP/Vulkan determinism, thermal/power stability, and vLLM (ROCm, `tp=2`) qualification on dual RX 7900 XTX.
