# Inference performance experiment plan

Start with token accounting. Then test two independent opportunities on the Threadripper 3970X with dual RX 7900 XTX cards. Select GPU power policy by workload and establish how much the downgraded PCIe link costs during real inference. Keep the current defaults while collecting evidence.

This is a proposed work sequence for the [roadmap](ROADMAP.md). All measurements below come from the [December 2026 results, sections 6–8](BENCHMARK-RESULTS-0.1.md). No new hardware results are claimed.

## 1. Make serving results reproducible

Radiance produced 2.34–2.50 tokens per streamed chunk with speculative decoding. The [serving client](../src/smoothllm/serving_bench.py) counts content and reasoning chunks, skips usage-only events and labels gaps between chunks as inter-token latency. The published completion-token measurements need a reproducible path through the bundled CLI.

- [ ] Request streaming usage where supported. Parse final usage independently of content. Record completion counts per request and report the fraction with valid usage. When coverage is incomplete, mark aggregate token throughput unavailable. Keep chunk rate and report failures separately.
- [ ] Divide total successful completion tokens by the measured wall time for the entire concurrent run, excluding warmup. Keep first-content latency, inter-chunk gaps and total request time separate. Version the report and update comparisons so old chunk intervals cannot be mistaken for token intervals.
- [ ] Record the prompt-set hash, seed, warmup, cache conditions, engine build, model hash and actual input and output lengths. Reject mismatched workloads for promotion.
- [ ] Test two streams with four reported tokens delivered in two versus four chunks over equal elapsed time. Require identical token rates and distinct chunk rates. Cover missing usage, reasoning-only output, interrupted streams and failed requests.

**First deliverable** — Publish raw reports for a fixed set of unique prompts, 512 requested output tokens and concurrency 1, 4 and 8. Reconcile counts with server totals. Keep the [short vLLM suite](../bench/suites/0.2-vllm-serving.json) for smoke testing.

## 2. Test an opt-in layer-split GPU profile

| Workload | Recorded comparison | Decision to test |
|---|---|---|
| llama.cpp HIP layer split on 7.2.15 | 67.22 → 74.33 tokens/s with high DPM | Can the 10.57% gain survive cold starts and resume? |
| llama.cpp Vulkan layer split on 7.4-rc6 | 56.68 → 90.78 tokens/s with high DPM | Does the 60.2% gain reproduce on the qualified kernel? |
| Radiance tensor parallel, two GPUs, concurrency 8 | 323.4 → 296.2 chunks/s with high DPM | Retain COMPUTE with automatic clocks and verify using completion tokens. |

- [ ] On one fixed kernel at a time, alternate automatic and high DPM in A/B/B/A order. Capture both cards' memory and core clocks, board power, temperatures, prompt processing and decode. Repeat after idle, sustained load and S3 resume.
- [ ] Give the [TuneD hook](../packaging/tuned/profiles/smoothllm-performance/script.sh) and [resume path](../src/smoothllm/power.py) one policy implementation. Today resume requests COMPUTE before TuneD reloads, and the stop hook writes auto without restoring the previous profile.
- [ ] Save each selected GPU's previous state, verify writes, recover after partial failure and test restoration on stop. Leave unrelated devices and administrator overrides alone.

Ship a selectable layer-split profile only on combinations that pass the gates below. Keep selection explicit until mixed workloads and transitions have been tested.

## 3. Quantify the PCIe penalty

GPU 0 negotiated Gen4 x8 despite x16 capability. Pinned host transfers reached 12.54 GB/s versus 23.95 GB/s on GPU 1. Peer copies reached about 14.1 GB/s in either direction. The earlier IOMMU change improved serving throughput by 6.8–9.4%, but that experiment cannot predict the benefit of x16.

1. Save [endpoint and bridge topology](../src/smoothllm/topology.py) under load after cold boot and resume. Check slot wiring, bifurcation, shared lanes and corrected errors before arranging any hardware changes.
2. Measure both peer directions separately and simultaneously from 4 KiB to 512 MiB. Record p50/p95/p99 transfer latency and bandwidth. Include pinned host transfers as a control.
3. If x16 is available, repeat with identical software, clock policy and workload. Compare small-transfer latency, first-token latency and completion throughput at concurrency 1, 4 and 8. Keep ACS and IOMMU enabled.

If only bulk copies improve, document the loading benefit separately and investigate synchronization before recommending a slot change for decode.

## 4. Choose the next experiment from the trace

Capture a short decode timeline with [ROCprofiler-SDK](https://rocm.docs.amd.com/projects/rocprofiler-sdk/en/develop/how-to/using-rocprofv3.html) where supported. Correlate kernel dispatches and copies with CPU scheduling and engine timestamps. Check coverage for direct AQL submission. Confirm gains with tracing disabled.

| Observed symptom | Controlled experiment | Primary outcome |
|---|---|---|
| GPU idle gaps align with host wakeups | Test service CPU weight, then topology-aware placement separately under background load | p99 first-content latency and migrations |
| A small set of kernels dominates | Repeat upstream Radiance tuning, which previously improved chunk rate by about 6% at concurrency 1 and 4. Test library tuning only for verified calls. | Completion tokens/s and output correctness |
| Hybrid decode saturates memory bandwidth | Sweep physical cores, then SMT. On the i7-14700K compare P-cores with mixed cores. | Fewest threads within baseline noise of peak decode |
| File refaults coincide with stalls | Compare bounded service memory protection with defaults under repeatable I/O pressure. Track system memory headroom. | Tail latency, refaults and memory pressure |
| Wake-to-first-token is slow | Compare no hint, the [existing prefetch hint](../src/smoothllm/power.py) and bounded reads of missing regions. Verify residency because [WILLNEED](https://man7.org/linux/man-pages/man2/posix_fadvise.2.html) may read only part of a file. | Client wake request to first content, cold and warm |
| Startup repeats compilation | Isolate per-service caches by hardware, runtime and engine build. Test invalidation and fallback after upgrades. | Cold and warm service readiness |

## 5. Decide what ships

Apply the [benchmark protocol](BENCHMARKS.md) and [scope guardrails](SCOPE.md) to each candidate.

- Hold everything except the tested variable fixed. Publish raw paired runs, dispersion, failures and resolved runtime state. Require improvement beyond the project's 2σ threshold on bare metal.
- Test short prompts, populated 8K and 32K contexts, then 128K where supported. Record actual context occupancy. Run mixed prefill and decode for 30–60 minutes and report latency tails, throughput, peak memory and energy per completion token. Label GPU-only power separately from wall power.
- Require three-repeat greedy determinism, clean ABI resolution, thermal stability, successful resume and verified rollback. Reject reliability or security regressions. Keep tuning local to the workload and preserve engine configuration.
- Record a decision for each candidate with its supported hardware, primary metric, trade-offs and rollback steps. Keep the current setting when the effect is within noise.

**Stretch goals** — Reproduce the historical baselines before targeting 210 tokens/s for Radiance at concurrency 1 (previously 194.1), 750 aggregate at concurrency 8 (686.7), and 100 tokens/s for Vulkan decode (91.29). These results used experimental builds. Each target requires its own matched comparison and carries no release commitment.
