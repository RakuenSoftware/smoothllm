# Inference performance experiment plan

First prevent silent stream truncation. Use direct connections for serving baselines until the proxy passes the checks below. Measure monitoring overhead and validate token accounting before comparing GPU power policies or PCIe links on the dual RX 7900 XTX host. Follow up with endurance and upgrade tests before recommending new defaults.

This is a proposed work sequence for the [roadmap](ROADMAP.md). Historical measurements come from the [December 2026 results, sections 6–8](BENCHMARK-RESULTS-0.1.md) and [model I/O study](ACCELERATOR-IO-RESEARCH.md). No new hardware results are claimed.

## Before benchmarking

### Fix the wake proxy timeout first

**Reproduced locally on 2026-12-12.** A synthetic TCP server on loopback accepted a request and delayed its reply. A second test sent one byte immediately and delayed the next byte. Both used the default [wake proxy](../src/smoothllm/wake.py) with an already listening target. No GPU or suspend cycle was involved.

| Server behavior | Direct client | Proxied client |
|---|---|---|
| Reply after 100 ms | Reply at 100 ms | Reply at 101 ms |
| Reply after 600 ms | Reply at 601 ms | EOF at 352 ms without a reply |
| Send A, wait 600 ms, send B | Received both bytes | Received A, then EOF after 350 ms |

The connected upstream socket retains the connection timeout. On the immediate connection path the default is 350 ms. The post-wake polling path can leave a different timeout on the socket. When a read times out, `_pipe_socket` catches the socket error and shuts down the forwarding direction. A partial response can therefore look successful to a client that accepts any text before EOF.

- [ ] Keep short connection attempts and the overall wake deadline. Set the established socket's streaming policy explicitly on every successful connection path. Handle disconnects and cleanup independently of the connection deadline.
- [ ] Extend [wake tests](../tests/test_wake.py) with delayed first data and a pause between chunks on both immediate and simulated post-wake connections. Require exact payloads, the terminal event and clean worker exit. Retain the unreachable-target and concurrent wake checks.
- [ ] Replay long prompts directly and through the proxy. Reject incomplete streams even when the first chunk arrived quickly. Report completion rate alongside latency.

### Measure the cost of monitoring

The [sleep daemon](../src/smoothllm/power_cli.py) collects a full [system report](../src/smoothllm/system.py) each poll (default 30 seconds), including runtime probes such as `vulkaninfo --summary` and `tuned-adm active`. A [SmoothGUI refresh](../ui-smoothgui/src/App.tsx) concurrently requests diagnostics, power status and a rollback plan. Each [API handler](../src/smoothllm/admin_api.py) collects another report. The duplicate work is confirmed. Its effect on inference is unmeasured.

1. Timestamp probe starts and finishes. Replay the same sustained load with the dashboard closed, then with scripted refreshes. Compare host CPU time, GPU clock transitions and p99 chunk gaps. Measure idle wall power separately.
2. Test a lightweight sleep check that reads only live eligibility inputs. Separately test sharing one in-flight inventory scan across concurrent dashboard requests. Refresh static inventory after hardware or package changes.
3. Keep activity and sleep decisions live. Test active inference, missing sensors and resume. Reject any change that allows sleep during work or hides a failed probe.

## 1. Make serving results reproducible

Radiance produced 2.34–2.50 tokens per streamed chunk with speculative decoding. The [serving client](../src/smoothllm/serving_bench.py) counts content and reasoning chunks, skips usage-only events and labels gaps between chunks as inter-token latency. The published completion-token measurements need a reproducible path through the bundled CLI.

- [ ] Request streaming usage where supported. Parse final usage independently of content. Record completion counts per request and report the fraction with valid usage. When coverage is incomplete, mark aggregate token throughput unavailable. Keep chunk rate and report failures separately.
- [ ] Divide total successful completion tokens by the measured wall time for the entire concurrent run, excluding warmup. Keep first-content latency, inter-chunk gaps and total request time separate. Version the report and update comparisons so old chunk intervals cannot be mistaken for token intervals.
- [ ] Record the prompt-set hash, seed, warmup, cache conditions, engine build, model hash and actual input and output lengths. Reject mismatched workloads for promotion.
- [ ] Test two streams with four reported tokens delivered in two versus four chunks over equal elapsed time. Require identical token rates and distinct chunk rates. Cover missing usage, reasoning-only output, interrupted streams and failed requests.

**First deliverable** — Publish raw reports for a fixed set of unique prompts, 512 requested output tokens and concurrency 1, 4 and 8. Reconcile counts with server totals. Keep the [short vLLM suite](../bench/suites/0.2-vllm-serving.json) for smoke testing.

### Establish a baseline with today's CLI

Use the [operator smoke test](OPERATOR-GUIDE.md) to check transport and output before changing the client. The following example assumes a running local endpoint. Run once per condition with a distinct output directory.

```bash
out=results/auto-run-01
mkdir -p "$out"
for c in 1 4 8; do
    smoothllm-bench serve --url http://127.0.0.1:8000/v1/chat/completions \
        --model qwen4-iq6r --concurrency "$c" --requests 64 \
        --warmup 2 --seed 42 --max-tokens 512 --output "$out/c$c.json"
done
```

The client reuses one prompt for warmup and measurement. Label this run **repeated prompt**. Check failures and consult server logs for output lengths before interpreting requests per second. A server closing the stream after one text event can currently count as success. Add a truncated-stream fixture and require the endpoint's documented completion signal for a verified result.

### Measure capacity under realistic arrivals

The following tests require a workload driver beyond the current CLI.

| Question | Paired workloads | Decision metric |
|---|---|---|
| Is prompt reuse hiding prefill cost? | Replay distinct prompts, then prompts sharing a long prefix. Match input lengths and output limits. Use separate warmup prompts and record cache hits when exposed. | First-text p50/p95 by prompt class |
| When does queueing dominate? | Replay the same scheduled arrivals at increasing requests/s, independent of completions. Repeat with a short burst at the same mean rate. | Successful requests meeting both latency budgets per second |
| Does prefill interrupt decode? | Start short interactive streams, then inject an 8K or 32K prompt at a fixed offset. Compare with an uninterrupted control. | Longest chunk gap per existing stream and recovery time |
| Is the client the bottleneck? | Replay against a warm server from loopback and a dedicated LAN host. Compare direct and wake-proxy paths from the same client separately. | Client dispatch lag, server completion rate and client-visible latency |

Choose first-text and total-latency budgets before testing. Count from scheduled arrival, retain timeouts and report offered, dispatched, failed and on-time requests. If dispatch itself falls behind, repeat with more client capacity. Report sample counts alongside tails. A 64-request smoke run cannot establish a stable p99.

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

If slot changes also alter the upstream bridge or GPU ordering, identify cards by PCI address and stable device ID and report the full topology change. Do not attribute the result to lane width alone. If only bulk copies improve, time actual model loading before claiming a startup gain. Investigate synchronization before recommending a slot change for decode.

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

### Separate wake time from model loading

The [I/O study](ACCELERATOR-IO-RESEARCH.md) measured 2.53 GiB/s on a cold GGUF shard and a 64.4 s Radiance startup with CPU-side unpacking. These are different workloads. Time the same model through each stage before changing storage policy.

1. Compare a warm request, an awake service restart with cached files, a cold service start and S3 resume. Keep the model, client and network path fixed.
2. Measure request to first text on the client. On the host, correlate [resume timings](../src/smoothllm/power.py) with file residency, physical reads, CPU unpacking, host-to-device copies, readiness and the first completed generation. Record overlapping stages on a timeline to avoid double counting.
3. If files are resident and startup is still slow, skip prefetch trials. Test CPU contention during unpacking or runtime cache reuse. If the delay precedes service startup, inspect wake and device readiness before changing the settle interval.

### Additional candidates by hardware

| Candidate | Experiment | Stop condition |
|---|---|---|
| Power efficiency on dual GPUs | Sweep supported power limits within factory specifications at fixed load. Integrate both boards' power over the same timed interval and divide by successful completion tokens. Repeat at the wall when metering is available. | Discard points that miss the latency budget or sacrifice reliability. Restore the original limit after each trial. |
| Shared-memory accelerators | On [qualified physical UMA hardware when available](UMA-RELEASE-RESEARCH.md), sweep context occupancy at fixed concurrency. Track memory pressure, refaults, allocation failures and GPU activity against a single shared RAM budget. | Stop before exhausting OS headroom. Report the last stable workload size separately from throughput. |
| Runtime upgrade regressions | On a disposable installation, replay the last qualified workload before and after a runtime update with cold and warm compilation caches. Check the actual mapped libraries and compare generated output. | Roll back on ABI or correctness failures. If only cold startup regresses, investigate cache rebuilding before retuning decode. |

### Test long-running service stability

Run an 8–24 hour replay with alternating short and long contexts, concurrency changes and scripted cancellations. Repeat an identical fixed probe at startup, hourly, after draining requests and after a service restart. Compare like-for-like probes at similar temperatures.

Track per-device VRAM, host-backed GPU memory, host RSS, allocation failures, completion rate, first-text latency and throughput. Separate intentional cancellations from failures. If memory grows and performance falls, check whether draining or restarting restores the baseline. Require allocator or eviction evidence before attributing drift to fragmentation. Stop on thermal limits, device resets or loss of OS memory headroom.

### Follow-up tests when the evidence warrants them

| Trigger | Next comparison | What would justify a change? |
|---|---|---|
| CPU and GPU wait during hybrid decode | Time CPU work and transfers alone, then together. Compare pinned and pageable buffers at fixed placement in a separate microbenchmark. | A trace shows less waiting and the same hybrid model finishes faster. |
| Latency spikes coincide with maintenance | Correlate timer logs with stalls. Test lower I/O weight or bounded idle scheduling for one nonurgent job at a time. | Tail latency improves and jobs still meet deadlines. Keep security updates on schedule. |
| First request slows after idle | Compare boot, 30 minutes idle, service restart and S3. Where supported, test driver persistence separately from model residency. | First-text latency improves within the idle power budget and sleep still works. |
| Speculative decoding varies by task | In an opt-in engine trial compare the recorded depth of six with disabled and other supported depths across code, reasoning and structured output at concurrency 1 and 8. | Acceptance rate explains a gain in verified completion tokens/s without quality or tail regressions. Keep engine choices user-owned. |
| A generic runtime misses a fast path | Compare portable and architecture-specific builds from the same revision. Verify the loaded libraries and executed kernels. | A repeatable gain survives correctness and ABI checks. Retain a portable fallback and report build gains separately from OS gains. |

### Carry evidence across upgrades

Save the last qualified workload, hardware topology, runtime manifest, raw runs and power policy with the [rollback record](../src/smoothllm/rollback.py). After a kernel, firmware, driver or runtime update, replay the same probes. Flag mismatched workloads separately from regressions. Confirm regressions on a repeat run before recommending rollback.

Use this history to guide hardware purchases. For example, recommend a lane upgrade only if a matched topology test improved the target workload. Where comparable hardware and pricing are available, report additional on-time completions per second per euro alongside energy per completion. Leave the recommendation open when evidence is missing.

## 5. Decide what ships

Apply the [benchmark protocol](BENCHMARKS.md) and [scope guardrails](SCOPE.md) to each candidate. Keep application tuning, hardware changes and OS policy in separate comparisons.

**Proposed serving comparison.** Pick one primary metric per workload before collecting data. Run three A/B/B/A blocks as a starting point, with identical warmup and starting thermal conditions. Use one observation per complete run per metric. Preserve the block order to expose drift. Repeat on a fresh boot before promotion.

The current [compare-serve implementation](../src/smoothllm/serving_bench.py) reports percentage changes only. For repeated serving runs, apply the [existing throughput convention](../src/smoothllm/bench.py) to the run summaries. Compute the threshold as `2 × sqrt(sd_A² + sd_B²)` using the sample standard deviations across runs. For throughput require `mean_B − mean_A` to exceed it. Reverse the sign for latency. Treat missing repetitions or differences below measurement resolution as inconclusive. This project decision rule does not estimate a confidence interval.

- Hold everything except the tested variable fixed. Publish raw paired runs, dispersion, failures and resolved runtime state. Require improvement beyond the project's 2σ threshold on bare metal.
- Test short prompts, populated 8K and 32K contexts, then 128K where supported. Record actual context occupancy. Run mixed prefill and decode for 30–60 minutes and report latency tails, throughput, peak memory and energy per completion token. Label GPU-only power separately from wall power.
- Require three-repeat greedy determinism, clean ABI resolution, thermal stability, successful resume and verified rollback. Reject reliability or security regressions. Keep tuning local to the workload and preserve engine configuration.
- Record a decision for each candidate with its supported hardware, primary metric, trade-offs and rollback steps. Keep the current setting when the effect is within noise.

**Stretch goals** — Reproduce the historical baselines before targeting 210 tokens/s for Radiance at concurrency 1 (previously 194.1), 750 aggregate at concurrency 8 (686.7), and 100 tokens/s for Vulkan decode (91.29). These results used experimental builds. Each target requires its own matched comparison and carries no release commitment.
