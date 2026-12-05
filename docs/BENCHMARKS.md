# Benchmark and release qualification

No performance claims until reproducible measurements exist.

## Baselines
Compare stock Debian 13, vendor-supported Ubuntu with official drivers, SmoothKernel without BORE, SmoothKernel with BORE, and full SmoothLLM tuning. Separate scheduler-only A/B from distribution and runtime changes. Match model hash, quantization, engine commit, compiler, runtime, context, prompt/output lengths, batch, sampling, concurrency, firmware, clocks, power limits and ambient conditions where possible. Record differences explicitly.

## Workloads
CPU-only, GPU-resident, CPU/GPU hybrid, single and multi-GPU, dense and MoE, short and long context, cold and warm model load, single interactive request, concurrent serving, background agents, CPU/memory/storage contention, sustained thermal soak. Include AMD HIP versus Vulkan, NVIDIA CUDA, and Intel SYCL versus ANV Vulkan; qualify OpenVINO and PyTorch XPU separately; compare correctness as well as speed. Use fixed seeds and representative prompts; record output validation and errors.

## Metrics
Prompt and generation tokens/sec separately, time to first token, p50/p95/p99 inter-token latency, request throughput, model load time, peak RAM/VRAM, GPU idle time, CPU scheduling delays, transfer bandwidth, energy/token and thermal stability. Distinguish wall power from GPU-only power. Warm up, repeat, publish dispersion and raw results. Report failed runs and OOMs, not just winners.

## Reference hardware
AMD RX 7900 XTX (single/dual), NVIDIA RTX 3090/4090, Intel Arc A770 16 GB and B580, Intel Core Ultra integrated GPU and hybrid CPU, Intel Xeon with AMX, and AMD Ryzen AI shared-memory systems are candidate targets, not certified hardware. Add NPU tests once driver/runtime support is qualified. Measure hybrid-core affinity, integrated GPU memory contention, discrete GPU transfers and auxiliary workload energy.

## Release gates
Build and boot shared kernel; test signed DKMS and firmware; run physical AMD/NVIDIA/Intel compute tests and fallback; run correctness, regression, sustained load, multi-GPU and upgrade/rollback tests. Record exact compatibility tuples. Define regression thresholds from baseline variance and workload objectives before promotion; do not invent universal percentages. Block stable promotion on correctness, security or reliability failure. Keep last known good kernel/runtime tuple and provide recovery instructions. Track security updates separately from performance experiments.

Benchmark tooling should export machine-readable JSON and human-readable summaries for SmoothGUI. Calibration uses a bounded subset; full release qualification is separate. Publish reproducible commands, manifests and raw measurements without personal identifiers or prompts.
