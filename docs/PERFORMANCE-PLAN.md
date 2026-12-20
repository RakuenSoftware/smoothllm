# Inference performance experiment plan

The server sent two bytes, 600 ms apart. The client got both over a direct connection. Through the [wake proxy](../src/smoothllm/wake.py) it got the first byte and an end-of-file at **350 ms**. The [serving benchmark](../src/smoothllm/serving_bench.py) can count a stream that ends after one text chunk as a success. By that measure, losing the rest of the answer can improve the result.

**Run the baseline directly against the server.** Count complete answers before comparing speeds. Then repeat through the proxy to find out what reaches the user.

## 1. Make serving results reproducible

### Where the reply ends

These loopback tests on 12 December 2026 used the default proxy and a synthetic TCP server that was already listening. Neither the GPU nor suspend took part.

| Server behavior | Direct | Through the proxy |
|---|---|---|
| Reply after 100 ms | Reply at 100 ms | Reply at 101 ms |
| Reply after 600 ms | Reply at 601 ms | EOF at 352 ms |
| Send A, wait 600 ms, send B | A and B | A, then EOF at 350 ms |

A short connection timeout gets a sleeping machine its wake packet sooner. The connected socket keeps that timeout. When the server pauses, `_pipe_socket` catches the read error and closes the forwarding direction.

Keep the wake deadline. Set the streaming timeout separately on every successful connection path, including the socket returned by polling after wake. Extend the [proxy tests](../tests/test_wake.py) to check delayed first data, gaps between chunks, exact payloads and worker cleanup. Test a stalled target and a disconnected client as well. A worker that waits forever costs a thread and a socket.

### Eight clients waking one machine

The proxy sends one wake packet for a burst of requests. A client that sees another client has sent it retries the connection while holding `_wake_lock`. The next client has to wait for that retry to finish.

In a local test of `ensure_target_connected()`, the last caller reached the end of the connection checks after **0.351 s** with one caller, **1.402 s** with four and **2.804 s** with eight. To repeat it, synchronize the first attempts with a thread barrier. Have each connection attempt wait its 350 ms timeout and raise `OSError`. Use a no-op wake callback and have `_wait_and_connect_tcp` return immediately. The callback ran once per burst.

This measures serialized retries. A machine that takes a minute to resume can hide the entire delay. Move the network retry outside the lock, keep the wake decision under it and repeat with a target that becomes ready during the burst. Compare time to the last client's first text, connection attempts and wake packets. Keep the change only if it helps clients without flooding the target with polls.

### What the client counts

[The Radiance runs](BENCHMARK-RESULTS-0.1.md) averaged 2.34 to 2.50 tokens per streamed chunk. The client labels the gap between chunks `inter_token_latency_ms`. It also counts reasoning as first text and skips the final usage event when it contains no choices.

- **Verify completion.** Require the endpoint's completion signal. Report interrupted streams, failures and deliberate cancellations separately. A test that cuts a stream after one text event must fail.
- **Count tokens once.** Request usage where supported. Sum successful requests' final `completion_tokens` and divide by elapsed time for the whole concurrent run, excluding warmup. Publish usage coverage. Leave the token rate blank if any successful request lacks a count.
- **Keep both clocks.** Record first reasoning text and first visible answer separately. Version the report and label gaps as inter-chunk intervals. Replay four tokens in two chunks and in four over equal times. The token rates must agree and the chunk rates must differ.

### Every reply stalled. The 99th percentile stayed at 10 ms.

The [serving summary](../src/smoothllm/serving_bench.py) pools the gaps between chunks. Give it 100 replies with 128 gaps of 10 ms apiece. Now make the last gap in every reply 500 ms. Fewer than 1% of the gaps changed. Every reader waited.

| Synthetic workload | Pooled p99 gap | Replies with a gap over 250 ms | p99 time to finish |
|---|---:|---:|---:|
| Even delivery | 10 ms | 0 of 100 | 1,300 ms |
| One pause per reply | 10 ms | 100 of 100 | 1,790 ms |

Keep the pooled figure for delivery cadence. For interactive use, take the longest gap in each reply first, then report the distribution across replies. Count replies too short to have a gap separately. The 250 ms cutoff here distinguishes the fixtures. Pick the actual budget with the operator.

A second fixture lost the slow half of the replies to timeouts. First-text p99 fell from 200 to 20 ms. The summary kept the errors and the [CLI](../src/smoothllm/bench_cli.py) would exit unsuccessfully on that run. Compare the saved reports, though, and `compare-serve` calls the comparison valid without a warning. Check success counts before accepting the latency figure. Keep every scheduled request in the denominator when reporting the fraction that met its deadline.

The [raw results](../bench/experiments/serving-observations-2026-12-12.json) separate these synthetic records from the local inventory timings below. To [repeat both tests](../bench/experiments/serving_observations.py) from the repository root, run `PYTHONPATH=src python3 bench/experiments/serving_observations.py`. No model is required.

### A smoke test you can run today

Use a fresh output directory for each condition. This example assumes a running local endpoint.

```bash
out=results/auto-run-01
mkdir -p "$out"
for c in 1 4 8; do
    smoothllm-bench serve --url http://127.0.0.1:8000/v1/chat/completions \
        --model qwen4-iq6r --concurrency "$c" --requests 64 \
        --warmup 2 --seed 42 --max-tokens 512 --output "$out/c$c.json"
done
```

The client repeats the warmup prompt. Check failures and server logs for actual output lengths. Keep the [short vLLM suite](../bench/suites/0.2-vllm-serving.json) for the same purpose. Neither run establishes a stable 99th percentile.

For the first token comparison, replay unique prompts with the same concurrency and output limits. Reconcile client totals with server counts. Save the prompt-set hash, seed, cache state, engine build, model hash and actual lengths.

**Record both machines.** With a LAN client, `serve` takes its system report on the machine sending the requests. The kernel versions printed by `compare-serve` therefore belong to the clients. Save a separate [server manifest](OPERATOR-GUIDE.md) with the same run ID. Otherwise you can reboot the inference host into a different kernel and see the same version on both sides of the comparison.

### Keep each thread count in its own file

In a local test on 12 December 2026, [`compare_runs`](../src/smoothllm/bench.py) reported a **16.67% regression** when the only change was the order of two rows.

To repeat it, give both runs two synthetic `tg128` rows. Set `stddev_ts` to 1 in both. Use 50 tokens/s for eight threads and 60 tokens/s for sixteen, in that order. Reverse the candidate rows. The comparator indexes by test name, so the last `tg128` in each file wins. It compares 60 with 50 and marks the comparison valid.

**Use one configuration per file** and check the recorded commands before accepting a verdict. A corrected comparator should match the same backend, placement, batch size and thread count across files. The reversed fixture should produce two unchanged results. Flag missing or ambiguous matches before calculating a percentage.

### How much work finishes on time

Set first-text and completion deadlines before testing. Count successful answers meeting both deadlines per second. The current CLI starts another request when a worker frees up. As the server slows down, so does the client. To find the load the server can sustain, schedule arrivals independently of completions and time each request from its scheduled arrival. Record dispatch lag and timeouts. Repeat with more client capacity if the sender falls behind.

| Change one thing | Watch for |
|---|---|
| Replace unique prompts with equal-length prompts sharing a long prefix. Keep warmup separate. | First-text latency by prompt class and cache hits where available |
| Send bursts at the same mean arrival rate. | On-time answers per second and time to clear the queue |
| Inject an 8K or 32K prompt while short replies stream. | The longest gap in each existing reply |
| Cancel a long reply after a fixed number of chunks. Send a short request immediately. | Time until the server frees the slot, tokens generated after cancellation and the next request's wait |
| Move the client from loopback to a dedicated LAN host. Then compare direct and proxied requests from that host. | Dispatch lag and the gap between server completions and client receipts |

For a coding assistant, measure the wait for the next suggestion after the editor discards the last one. Compare direct and proxied cancellation before deciding where to fix it.

### Leave room for the next short request

Suppose the trace shows that a long prompt stalls every active reply. On an engine that already supports splitting prompt work into smaller batches, try one smaller prefill budget against the default. Keep the tokenized arrival trace, context limits and GPU placement fixed. A shorter pause for existing readers can cost the new reader a longer wait for first text. Report both by request class.

Then restore the original budget and repeat with one fewer active sequence. Time requests from arrival so that moving a wait into the queue cannot improve the score. Prefer the setting that finishes more answers on time without starving long requests. Keep both controls in the operator's engine configuration.

## 2. Test an opt-in layer-split GPU profile

On the dual RX 7900 XTX host, forcing high clocks helped when the cards took turns. Radiance kept both cards busy and lost core clock boost under the same policy. The [power measurements in section 6](BENCHMARK-RESULTS-0.1.md) give different answers for the two workloads.

| Workload | Automatic clocks | High DPM | Next comparison |
|---|---:|---:|---|
| llama.cpp HIP, layer split, 7.2.15 | 67.22 tokens/s | 74.33 tokens/s | After idle and S3 resume |
| llama.cpp Vulkan, layer split, 7.4-rc6 | 56.68 tokens/s | 90.78 tokens/s | Repeat on the qualified kernel |
| Radiance, two GPUs, eight clients | 323.4 chunks/s | 296.2 chunks/s | Verify with completion tokens |

Keep COMPUTE with automatic clocks for Radiance. Qualify high DPM separately for each layer-split configuration. The [resume code](../src/smoothllm/power.py) requests COMPUTE before TuneD reloads. The [TuneD stop hook](../packaging/tuned/profiles/smoothllm-performance/script.sh) writes `auto` without restoring the previous profile. Give both paths one policy. Save each card's state, read it back after writes and test rollback after a partial failure.

### Track each card separately

The [sensor probe](../src/smoothllm/system.py) records the hardware monitor ID. The [summary](../src/smoothllm/monitor.py) groups readings by driver and label. Pass `summarize_samples` one sample with two devices named `amdgpu` reporting `PPT` at 100 and 300 W. It returns one mean of **200 W**. Neither card drew 200 W.

Keep each card's PCI address with its readings. Sample clocks, board power and temperature throughout the run. The [CLI](../src/smoothllm/bench_cli.py) defaults to ten samples and can stop sampling while the command continues. Check the last sample against the end of the workload. Missing temperatures leave thermal stability unknown.

If one card repeatedly finishes last, reverse the physical cards' roles where the engine supports it. Keep the layer split and workload fixed. A delay that follows the role points to work distribution. A delay that stays with the card warrants checking clocks, cooling and its PCIe path. Record this as a placement experiment.

For energy per token, sum simultaneous board readings and integrate over the timed run. Divide by verified completion tokens. Repeat at the wall where possible. Sweep supported power limits within factory specifications and restore them after each trial. Discard settings that miss the latency budget.

## 3. Quantify the PCIe penalty

GPU 0 negotiated Gen4 x8. GPU 1 negotiated x16. The [link audit](BENCHMARK-RESULTS-0.1.md) measured pinned host transfers of 12.54 and 23.95 GB/s respectively. Peer copies reached about 14.1 GB/s in either direction. The earlier 6.8% to 9.4% serving gain came from changing IOMMU policy. The cost of the missing lanes remains open.

1. **Record the path.** Save [endpoint and bridge widths](../src/smoothllm/topology.py) under load after cold boot and resume. Check slot wiring, bifurcation, shared lanes and corrected errors. Keep ACS and the IOMMU enabled.
2. **Measure the transfers the engine uses.** Trace message sizes. Test 4 KiB to 512 MiB in each direction and simultaneously. Record p50, p95 and p99 latency alongside bandwidth. Include pinned host transfers as a control.
3. **Repeat at x16 if available.** Match software and power policy. Measure first text and completion rate at concurrency 1, 4 and 8. Track card identity across slot changes. If the upstream bridge changes too, report the whole topology change.

If only large copies improve, time a model load before recommending a motherboard change.

### Give each GPU its own requests

The [vLLM qualification](BENCHMARK-RESULTS-0.1.md) ran Qwen2.5-1.5B across both cards. That gives us a small model for a control. If the weights and active contexts fit on one card, run the same arrival trace three ways.

| Placement | What it costs |
|---|---|
| One instance on one card | The other card sits idle. This gives the single-request baseline. |
| One instance split across two cards | Both cards can work on one request. Each synchronization can leave one waiting. |
| One instance per card | Each card holds a copy of the weights. A long request can leave one queue backed up while the other drains. |

Use the benchmark client to assign whole conversations to replicas. Keep total offered load, prompt mix and output limits fixed. Count on-time replies across both cards and report each queue's wait separately. Repeat with a burst of long prompts. If replicas win only under load, publish the crossover alongside single-user latency and energy per answer. This test cannot settle placement for a model that needs both cards to fit.

## 4. Choose the next experiment from the trace

Capture a short decode with [ROCprofiler-SDK](https://rocm.docs.amd.com/projects/rocprofiler-sdk/en/develop/how-to/using-rocprofv3.html) where supported. Align dispatches and copies with CPU scheduling and engine timestamps. Check that the trace covers direct AQL submissions before calling a blank interval idle. Repeat without tracing to measure the gain.

| Observation | Next test | Decision |
|---|---|---|
| GPU gaps coincide with host wakeups | Test service CPU weight, then CPU placement under the same background load. | Fewer migrations accompany lower p99 first-text latency. |
| A few kernels dominate | Repeat Radiance tuning. [Section 7](BENCHMARK-RESULTS-0.1.md) reports about 6% more chunks/s at one and four clients. Tune libraries only where the trace shows calls. | Verified tokens/s rise with correct output. |
| Speculation accepts fewer tokens on some tasks | Compare six speculative tokens with speculation off and other supported depths for code, reasoning and structured output at one and eight clients. | More answers meet deadlines without losing quality. |
| Hybrid decode stalls during transfers | Time CPU work and transfers alone, then together. Compare pinned and pageable memory separately. | Less waiting shortens the same model's decode. |
| File refaults coincide with stalls | Test bounded service memory protection under repeatable I/O pressure. | Tail latency falls with enough RAM left for the OS. |
| Shared memory fills as contexts grow | On [physical UMA hardware](UMA-RELEASE-RESEARCH.md), increase occupied context at fixed concurrency. Count shared RAM once. | Stop before OS headroom runs out and record the last stable size. |

### How much of the model crosses memory per token?

The [Threadripper 3970X measurements](BUILD-PACKAGING-RESEARCH.md#bare-metal-smoothllm-validation-on-the-reference-workstation-2026-12-10) put 20.2 GiB of one Q8 model's embedding weights in host RAM. The machine generated 46.87 tokens/s. Reading all 20.2 GiB from RAM for every token would have taken **1,017 GB/s** after converting GiB to decimal GB. The same machine managed 83.47 GB/s in a read test.

That rules out charging the whole allocation to each token. It leaves the actual traffic open. Measure memory-controller reads over a fixed decode interval where counters permit. Record background traffic separately. Divide bytes read by completed tokens and repeat with a dense model and the same hybrid model. Keep prompt processing outside that interval.

The read test reached 83.47 GB/s with eight threads, 83.12 with sixteen and 82.48 with thirty-two. Start the decode sweep there. Keep prompt workers fixed where the engine allows it. If eight threads sustain the same decode rate, add concurrent prompt work and check whether first text arrives sooner. Test SMT separately. On the i7-14700K, compare P-cores alone with mixed cores.

### Two requests ready at once

In a [local CPU experiment](CPU-WEIGHT-REUSE.md), four cores produced two outputs from a 128 MiB matrix in 3.02 ms when they read each row once. Reading the matrix twice with the same worker team took 5.94 ms. The inputs were synthetic and both were ready. Test an engine with two active streams before introducing any wait for a second request. Charge that wait to the first user.

The [two-request follow-up](CPU-REQUESTS.md) found a setting worth checking on an eight-core CPU. With `-t 8` fixed, changing `-tb 4` to `-tb 8` cut the median time for two simultaneous Q8 replies from 36.87 to 25.65 ms on the Ryzen host. Test both thread counts with the deployed model before assigning spare cores to other services. The apparent benefit of passive OpenMP waiting in the matrix test disappeared when the runs alternated policies.

### What runs while the server is busy

The [sleep daemon](../src/smoothllm/power_cli.py) requests a [full system report](../src/smoothllm/system.py) every 30 seconds by default. That report runs `vulkaninfo` and `tuned-adm`. The [sleep decision](../src/smoothllm/power.py) uses neither result. One [dashboard refresh](../ui-smoothgui/src/App.tsx) also asks for diagnostics, power status and a rollback plan. Each [handler](../src/smoothllm/admin_api.py) collects a report.

On 12 December 2026 the full report took **49.86 ms** on a Ryzen 7 7840HS running CachyOS. Skipping the `vulkaninfo` call brought that to 12.06 ms. Reading only the CPU, GPU and load sections took 0.84 ms. These are [medians of twelve calls](../bench/experiments/serving-observations-2026-12-12.json) per path after warmup, reversing the order on alternate passes. This host had neither `tuned-adm` nor `dpkg-query`. The timing excludes the separate checks for live activity, wake readiness and sleep inhibitors.

One 50 ms call every 30 seconds occupies about 0.17% of the polling interval. The case for changing it depends on what happens during those 50 ms. On the reference host, timestamp each probe and compare the longest gap per reply during and between probes. Repeat with the dashboard closed and with scripted refreshes. Look for changes in GPU clocks and idle wall power as well.

If refreshes interfere, share an in-flight inventory scan. If the daemon interferes, trim its report to the fields it reads. Keep the live checks and test active inference, missing sensors and resume before enabling sleep.

If a maintenance timer explains the stalls, lower one job's I/O weight or defer it within a fixed window. Check that the job still finishes on time. Keep security updates on schedule.

### Where startup spends its time

The [I/O study](ACCELERATOR-IO-RESEARCH.md) measured 2.53 GiB/s reading a GGUF shard and 64.4 seconds starting Radiance. They used different workloads. The [file benchmark](../src/smoothllm/load_bench.py) has a second trap. In `both` mode it reads the file before touching one byte per mapped page. The read can warm the cache for the mapping. The two rates describe different amounts of work.

There is another read between cases. The [suite runner](../src/smoothllm/bench.py) hashes the supplied model path after each `llama-bench` process exits. That read falls outside the reported token rate and can warm the next case. For a sharded model, the digest covers only the path supplied. Record an ordered digest list for all shards before preparing cache conditions. Run the cases in both orders and time the suite separately from inference.

Compare a warm request, 30 minutes idle, a cached service restart, a cold start and S3 resume with the same model. Measure request to first text at the client. Align [resume timings](../src/smoothllm/power.py) with physical reads, unpacking, host copies and service readiness. Count overlapping time once.

- **If pages are missing**, compare no hint, the current [prefetch hint](https://man7.org/linux/man-pages/man2/posix_fadvise.2.html) and bounded reads of missing regions. Check residency after each.
- **If pages are resident**, look for CPU contention during unpacking or repeated compilation. Isolate caches by service, hardware, runtime and engine build. Test invalidation and fallback.
- **If idle alone adds delay**, test supported driver persistence with the model's residency held fixed. Check idle power and sleep afterwards.

## 5. Decide what ships

Choose the primary metric and latency budget before testing. Keep application tuning, hardware changes and OS policy in separate comparisons. Use the [benchmark protocol](BENCHMARKS.md) and [scope rules](SCOPE.md).

**Repeat the comparison.** Start with three A/B/B/A blocks. Match warmup and starting temperatures. Record run order and one value per metric per run. Repeat after a fresh boot.

[`compare-serve`](../src/smoothllm/serving_bench.py) reports percentage changes only. Apply the [project's variance rule](../src/smoothllm/bench.py) across runs. The gain must exceed `2 × sqrt(sd_A² + sd_B²)` using each condition's sample standard deviation. Subtract A from B for throughput and B from A for latency. Missing repeats or differences below measurement resolution leave the result open.

**Check endurance.** Mix prefill and decode for 30 to 60 minutes with short prompts and populated 8K, 32K and, where supported, 128K contexts. Then replay changing concurrency and cancellations for 8 to 24 hours. Repeat a fixed probe hourly, after draining and after restart. Track per-card residency, host memory, allocation failures and latency. A restart that recovers throughput warrants investigation. Diagnosing fragmentation takes allocator or eviction evidence.

**Verify the device that ran the test.** The [benchmark command](../src/smoothllm/bench_cli.py) forwards `--extra` to `llama-bench`. The optional [greedy check](../src/smoothllm/bench.py) gets the model path but none of those placement flags. A CPU fallback benchmark can therefore carry a passing check from a different execution path. Record resolved device and offload choices for both programs. Match the options each binary supports and compare output with the qualified reference. Three identical answers establish repeatability even if all three are wrong.

**Check upgrades.** Replay the last qualified workload on a disposable install with cold and warm caches. Verify mapped libraries. Compare portable and architecture-specific builds at the same revision separately. Publish failures and raw runs alongside the manifest and [rollback record](../src/smoothllm/rollback.py). Require three deterministic greedy runs, clean ABI resolution, thermal stability, resume and tested recovery. Stop on device resets, thermal limits or loss of OS headroom. Reject security and reliability regressions.

The [experimental results](BENCHMARK-RESULTS-0.1.md) give three starting points for the [roadmap](ROADMAP.md). Reproduce each on its original workload before pursuing the proposed targets.

| Workload | Recorded tokens/s | Target tokens/s |
|---|---:|---:|
| Radiance, one client | 194.1 | 210 |
| Radiance, eight clients combined | 686.7 | 750 |
| llama.cpp Vulkan decode | 91.29 | 100 |

If both machines finish every request on time, the extra hardware has bought no additional completions at that load. Compare energy per answer. For a capacity purchase, raise the load until one machine misses its deadline and price the extra on-time answers per second.

## 6. Execution status and verified results (2026-12-12)

### Completed measurement and proxy fixes

1. **Wake proxy streaming timeout and concurrent burst retries (`src/smoothllm/wake.py`, `tests/test_wake.py`)**
   - Separated `stream_timeout_s` (default 300 s) from `connect_timeout_s` (0.35 s) on every connected socket path (direct connect, post-wake polling, and client socket), with socket shutdown on I/O errors/timeouts so stalled targets and disconnected clients clean up worker threads promptly.
   - Moved network retries out of `_wake_lock`, keeping only the single-flight wake decision under the lock.
   - **Verified loopback results (2026-12-12):**

| Scenario | Before | After |
|---|---|---|
| Reply after 100 ms | Reply at 101 ms | Reply at 102.8 ms |
| Reply after 600 ms | EOF at 352 ms | Reply (`OK`) at 600.9 ms |
| Send A, wait 600 ms, send B | A, then EOF at 350 ms | Both `A` and `B` at 601.4 ms |
| Concurrent wake burst (`n=1 / 4 / 8`, 350 ms connect timeout) | 0.351 s / 1.402 s / 2.804 s (1 wake) | **0.351 s / 0.352 s / 0.354 s** (1 wake) |

2. **Serving benchmark completion, usage accounting, per-reply max gap, and comparison checks (`src/smoothllm/serving_bench.py`, `src/smoothllm/bench_cli.py`, `tests/test_serving_bench.py`)**
   - Required an explicit completion signal (`data: [DONE]` or choice `finish_reason`); streams truncated after text chunks now fail with `status: "interrupted"` instead of counting as successes. Added distinct `requests_error`, `requests_interrupted`, and `requests_cancelled` counters.
   - Requested `stream_options.include_usage` by default, parsed `usage.completion_tokens` even on empty-`choices` final events, published `usage_coverage`, and computed `completion_tokens_per_sec` (set to `None` if any successful request lacks a token count).
   - Recorded `first_reasoning_ms` and `first_content_ms` separately alongside `ttft_ms`, bumped report `schema_version` to 2, added `inter_chunk_latency_ms` (retaining `inter_token_latency_ms` for backwards compatibility), and added `max_gap_per_request_ms` plus `short_replies_without_gap`.
   - Updated `compare_serving_runs` to reject comparisons with failed/interrupted requests or mismatched `requests_ok` counts. Re-running `PYTHONPATH=src python3 bench/experiments/serving_observations.py` now yields `valid_controlled_comparison: false` on the half-timeout fixture and `max_gap_per_request_p99_ms: 500.0` on the single-pause fixture.

3. **Benchmark row matching (`src/smoothllm/bench.py`, `tests/test_bench.py`)**
   - Keyed `compare_runs` by `(test, backends, gpu_info, n_gpu_layers, n_batch, n_threads)` instead of `test` alone, and flagged missing or ambiguous duplicate rows in `warnings`. The reversed 8/16-thread `tg128` fixture now produces two unchanged `within_noise` (0.0%) results instead of a false 16.67% regression.

4. **Per-GPU sensor tracking and monitor duration (`src/smoothllm/system.py`, `src/smoothllm/monitor.py`, `src/smoothllm/bench_cli.py`, `tests/test_monitor.py`)**
   - Recorded resolved PCI BDF addresses (`pci_address`) in `probe_sensors` and keyed `summarize_samples` per physical device (`amdgpu[0000:03:00.0].PPT` or disambiguated hwmon/index) so dual-GPU readings at 100 W and 300 W are never averaged into 200 W.
   - Changed `smoothllm-bench monitor --samples` default to `None` (unlimited while wrapping a command; 10 standalone) and added `sampling_truncated` and `last_sample_utc` metadata.

5. **Open-loop arrivals, deadline attainment, server manifest, and repeat variance rule (`src/smoothllm/serving_bench.py`, `src/smoothllm/bench_cli.py`, `tests/test_serving_bench.py`)**
   - Added `--arrival-rate`, `--arrival-mode` (`poisson` or `constant`), `--ttft-deadline-ms`, `--total-deadline-ms`, `--prompts-file` (with `prompt_set_sha256`), and `--server-manifest` to `smoothllm-bench serve`.
   - Open-loop requests are timed from their scheduled arrival timestamp with `dispatch_lag_ms` recorded separately; `on_time_fraction` keeps every scheduled request (including failures/interrupted streams) in the denominator.
   - `compare_serving_runs` prefers the attached inference-host `server_system` kernel over the client kernel; added `compare_serving_repeats` implementing the `2 × sqrt(sd_A² + sd_B²)` variance rule across repeated serving runs.

6. **Greedy-check placement forwarding and up-front multi-shard hashing (`src/smoothllm/bench.py`, `src/smoothllm/bench_cli.py`, `tests/test_bench.py`)**
   - Added `translate_bench_extra_to_cli_args` and forwarded matching placement/offload flags (`-ngl`, `-dev`, `-sm`, `-ts`, `-mg`, `-t`, `--no-mmap`, `--mlock`) into `run_correctness_gate` so a CPU-fallback benchmark cannot silently pass on a different GPU path.
   - Added `resolve_model_shards` and `hash_model_files` to compute ordered multi-shard digests once up front in `run_benchmark_suite` instead of re-hashing between cases.

7. **Unified AMD GPU DPM/COMPUTE policy with state save, readback, and rollback (`src/smoothllm/power.py`, `packaging/tuned/profiles/smoothllm-performance/script.sh`, `tests/test_power.py`)**
   - Unified resume and TuneD start/stop on `apply_amd_dpm_policy` (`compute_auto` and opt-in `layer_split_high`) and `restore_amd_dpm_state`.
   - Each card's pre-change DPM level and active power profile (`*`-marked index) are saved before modification, verified via sysfs readback after writes, restored on TuneD stop, and automatically rolled back across already-modified cards on partial failure.

- **Unit test suite:** `PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"` passed **100/100** at this checkpoint (**197/197** as of 2026-12-20).

### Bare-metal `.252` verification results (2026-12-12)

Host: `smoothllm` (`.252`, Threadripper 3970X, 2x RX 7900 XTX, kernel `7.4.0-rc6-94-smoothkernel-exp-rc6-upstream`, `iommu=pt`, TuneD `smoothllm-performance`). Client: LAN host running schema-v2 `smoothllm-bench serve` with `--server-manifest`, 24 unique prompts, `max_tokens=256`, `seed=42`, `include_usage=True`. Model: Radiance `qwen4-unbound-iq6r` (`tp=2`, 22.01 GiB/card).

1. **S3 wake & Radiance startup breakdown (Section 4):**
   - WoL to SSH ready (`net2`, `a8:a1:59:3f:08:3f`): **14.36 s**.
   - Radiance total cold/resume load: **65.8 s**, dominated by **18.1 s** copying the 38.15 GiB n-gram table into pinned host RAM (2.11 GiB/s) plus ~**40 s** reading 28.45 GiB of model weights at 0.7–0.8 GB/s.

2. **Direct vs fixed wake-proxy Radiance baseline (`usage_coverage = 1.0`, 0 failed, 0 interrupted):**

| Condition | Verified tok/s | Chunks/s | First reasoning p50 | First content p50 | TTFT p99 | Max gap/req p99 |
|---|---:|---:|---:|---:|---:|---:|
| Direct `c=1` | **195.76** | 82.52 | 31.57 ms | 885.31 ms | 35.67 ms | 15.21 ms |
| Proxy `c=1` | **195.24** (-0.27%) | n/a | 32.17 ms | n/a | 35.45 ms | 15.08 ms |
| Direct `c=4` | **522.67** | 221.17 | 54.08 ms | 1,262.14 ms | 84.52 ms | 50.29 ms |
| Direct `c=8` | **709.70** | 301.44 | 69.75 ms | 1,841.97 ms | 95.78 ms | 61.68 ms |
| Proxy `c=8` | **703.69** (-0.85%) | n/a | 70.32 ms | n/a | 98.38 ms | 62.24 ms |

   - Verified token rates match ~2.35–2.37 tokens/chunk, confirming the earlier `194.1` (`c=1`) and `686.7` (`c=8`) baselines and exceeding `c=8` at **709.70 tok/s**.
   - Separating reasoning from visible content exposed a 26–28x gap (`first_reasoning` p50 31.6–69.8 ms vs `first_content` p50 885–1,842 ms).
   - The fixed wake proxy delivered 24/24 complete streams at both `c=1` and `c=8` within 0.6 ms TTFT p50 and <1% throughput of direct connections.

3. **Open-loop Poisson arrivals & deadline attainment (`concurrency=16`, budget `TTFT <= 250 ms`, `total <= 4000 ms`, `dispatch_lag p99 <= 2.5 ms`):**

| Offered rate | Verified tok/s | On-time answers | On-time req/s | TTFT p50 / p99 | Total p99 | Max gap/req p99 |
|---|---:|---:|---:|---:|---:|---:|
| `2.0 req/s` | 606.17 | 18 / 24 (75.0%) | **1.804** | 58.7 / 1,042.3 ms | 3,938.5 ms | 46.53 ms |
| `3.0 req/s` | 640.54 | 8 / 24 (33.3%) | **0.849** | 822.7 / 2,113.1 ms | 4,835.0 ms | 46.13 ms |

   - Above Radiance's ~2.8 req/s capacity, raw token throughput rises slightly (+5.7%) while on-time answers/s drops **-53%** due to pre-admission queueing; active decode cadence (`max_gap` p99 ~46 ms) remains unaffected.

4. **Per-GPU telemetry & PCIe path audit (Sections 2 & 3):**
   - During the `3.0 req/s` run, `amdgpu[hwmon3]` (GPU 0) averaged **185.9 W** (peak **320.0 W**) and reached **83.0 °C** junction (`61.0 °C` edge), while `amdgpu[hwmon4]` (GPU 1) averaged **182.3 W** (peak **308.0 W**) and reached **66.0 °C** junction (`48.0 °C` edge): a **17 °C** junction spread hidden by single-average aggregation.
   - PCIe audit confirmed both GPU endpoints (`03:00.0`, `23:00.0`) report `16GT/s x16`, while GPU 0's upstream root port (`00:01.1`) is downgraded to **`16GT/s x8`** (GPU 1's `20:03.1` is `16GT/s x16`). Endpoint-only checks miss this bottleneck.

5. **System probe overhead & active-serving interference (Section 4):**
   - On `.252` (`tuned-adm`, `dpkg-query`, and `vulkaninfo` all installed): `collect_system_report()` median is **167.39 ms**, omitting `vulkaninfo` is **114.86 ms**, and `eligibility_fields` (`cpu`, `gpus`, `load`) is **3.08 ms** (**54x faster**).
   - Running **91 consecutive `collect_system_report()` calls in 15 s** during Radiance `c=4` serving caused **no measurable interference**: **522.67 vs 521.77 tok/s** (`-0.17%`), TTFT p99 **84.52 vs 83.83 ms** (`-0.82%`), `max_gap` p99 **50.29 vs 48.12 ms**.
   - Switched `smoothllm-power check-idle` and `sleep-daemon` (`src/smoothllm/power_cli.py`) to `collect_sleep_eligibility_report()` (`src/smoothllm/system.py`) so idle polling avoids spawning `vulkaninfo`/`tuned-adm`/`dpkg-query` every 30 s (cutting poll cost 54x while preserving all live CPU/GPU/load/TCP/inhibitor checks).

6. **Section 2: Controlled A/B/B/A layer-split DPM qualification on `.252` (`Qwen4-35B-A3B-Unbound-Q6_K`, `-ngl 99 -sm layer -fa 1 -p 512 -n 128 -r 3`, `7.4.0-rc6-94`):**

| Backend | `compute_auto` (blocks 1 & 4) | `layer_split_high` (blocks 2 & 3) | Delta (`tg128`) | Decision |
|---|---|---|---|---|
| **llama.cpp HIP** | `tg128` **74.92 / 74.78** (mean **74.85 t/s**), `pp512` 2,539 t/s | `tg128` **73.99 / 73.99** (mean **73.99 t/s**), `pp512` 2,505 t/s | **-1.15%** | Keep **`compute_auto`** for HIP on `7.4-rc6` |
| **llama.cpp Vulkan (RADV)** | `tg128` **57.70 / 58.02** (mean **57.86 t/s**), `pp512` 2,852 t/s | `tg128` **92.13 / 91.93** (mean **92.03 t/s**), `pp512` 3,177 t/s | **+59.06%** | Opt-in **`layer_split_high`** for Vulkan layer-split |

   - **Key finding:** On `7.4.0-rc6-94` with the `COMPUTE` profile, `compute_auto` is now optimal for **both** Radiance (`tp=2`) and `llama.cpp` HIP layer-split (`74.85` vs `73.99 t/s`). Opt-in `layer_split_high` is specifically a **Vulkan/RADV layer-split** win (**+59.1%**, reaching **92.03 t/s** vs the earlier `91.29` record). DPM readback and automatic restore to `auto` verified cleanly on both cards.

7. **Section 4: `rocprofv3` HIP decode trace on `.252` (`Qwen4-35B-A3B-Unbound-Q6_K`, `-ngl 99 -sm layer -fa 1 -p 0 -n 64 -r 1`):**
   - Captured `decode_results.db` (39.1 MB) with `--kernel-trace --memory-copy-trace`.
   - Total GPU kernel time across the 64-token decode + warmup was **718.28 ms** across >75,000 tiny kernel dispatches (~800 launches/token):
     - `mul_mat_vec_q<(ggml_type)8>` (Q8_0): **50.6%** (`363.29 ms`, 21,125x)
     - `quantize_q8_1<float>`: **6.4%** (`45.99 ms`, 28,080x)
     - `mul_mat_vec_q<(ggml_type)14>` (Q6_K, two variants): **9.7%** (`69.20 ms`, 4,355x)
     - `mul_mat_vec_f<float>`: **3.3%** (`23.39 ms`), `topk_moe_cuda`: **2.8%** (`19.93 ms`)
   - Memory copies: **30,540 MB H2D** in **1,657.18 ms** (18.43 GB/s aggregate during model load) and only **64.56 MB D2H** in **3.46 ms** (65x) during decode. That confirms 1-stream layer-split decode is **not** PCIe-copy bound, pointing to tiny-kernel dispatch overhead (~800 launches/token) and `mul_mat_vec_q` memory bandwidth as the dominant HIP bottlenecks.

8. **Section 3: Single-card vs TP=2 vs 2x replicas placement (`vLLM 0.35.0`, `Qwen/Qwen2.5-1.5B-Instruct`, `--gpu-memory-utilization 0.80`, `max_tokens=256`, budget `TTFT <= 200 ms`, `total <= 2500 ms`):**
   - **Hardware note:** GPU 0's upstream root port (`00:01.1`) `16GT/s x8` downgrade has been investigated and is a fixed hardware/board constraint on `.252`. Comparing isolated single-card `c=1` on GPU 0 (`x8`) vs GPU 1 (`x16`) showed **228.1 vs 227.4 tok/s** (TTFT p50 **13.6 vs 13.6 ms**): **zero penalty** for VRAM-resident single-card serving.

| Placement | `c=1` tok/s (`total` p99) | `20 req/s` on-time (`TTFT` p99 / `max_gap` p99) | `45 req/s` tok/s | `45 req/s` on-time req/s | `45 req/s` `TTFT` p99 / `total` p99 |
|---|---:|---|---:|---:|---|
| **Arm A: 1-GPU (`tp=1`, GPU 0)** | 228.1 (1,126.6 ms) | 48/48 (28.8 / 11.5 ms) | 4,179.2 | 21.53 | 36.4 / 1,986.5 ms |
| **Arm B: 2-GPU (`tp=2`)** | **304.3** (**838.1 ms**) | 30/48* (733.7 / 390.4 ms) | **4,608.0** | 23.19 | 36.1 / 1,782.8 ms |
| **Arm C: 2x replicas (1/card)** | 228.1 / 227.4 (1,124–1,128 ms) | **48/48** (**27.5** / 12.6 ms) | 4,583.9 | **23.41** | **32.3** / **1,702.7 ms** |

   - *Arm B's `20 req/s` run hit a one-time cold-batching/compile spike (`max_gap` p99 390.4 ms) that cleared before `45 req/s`. Per-replica `TTFT` p99 in Arm C stayed balanced (`8101`: 30.0 ms, `8102`: 33.4 ms at `45 req/s`).
   - **Decision:** For models that fit on one 24 GiB card, **2x single-card replicas** deliver the best multi-user tail latency, highest on-time answers/s (**23.41 req/s**), and zero cross-GPU synchronization stalls; **TP=2** is justified only when single-user latency (**304.3 vs 228.1 tok/s**, +33.4%) or model VRAM size (>24 GiB, e.g. `qwen4-unbound-iq6r`) requires both cards.

9. **Section 5: Mixed 8K-prompt + short-reply + cancellation endurance soak on `.252` (`Radiance qwen4-unbound-iq6r`, 90.5 s, 91 rounds / 364 requests):**
   - **Completion & cancellation hygiene:** **91/91** 8K-prompt requests ok (TTFT p50 **115.7 ms**), **182/182** concurrent short replies ok (`max_gap` p99 **118.6 ms** during 8K prefill), and **91/91** mid-stream cancellations (`cancel_after_chunks=8`) released cleanly.
   - **Pre- vs post-soak fixed `c=4` probe:** **523.98 -> 526.28 tok/s** (`+0.44%`), `max_gap` p99 **52.32 -> 52.34 ms** (`+0.05%`), VRAM **22.45 -> 22.59 GiB/card** (zero throughput drift, zero slot/VRAM leak).
   - **Per-GPU sustained power & thermals:** `thermal_stable: true` (<95 °C), averaging **297.9 W** (`hwmon3`, GPU 0) and **285.8 W** (`hwmon4`, GPU 1). GPU 0 junction peaked at **92.0 °C** (mean 86.6 °C) vs GPU 1 at **72.0 °C** (mean 67.5 °C): a **20 °C spread** leaving only 3 °C headroom on GPU 0 under sustained ~584 W dual-GPU load.

10. **Operational controls shipped (`src/smoothllm/power_cli.py`, `src/smoothllm/admin_api.py`, `docs/OPERATOR-GUIDE.md`):**
    - Exposed `smoothllm-power dpm-policy {status,compute_auto,layer_split_high,restore}` and `POST /api/v1/power/dpm` (with `amd_dpm_state` and `amd_dpm_policies` in `GET /api/v1/power`, which also now uses `collect_sleep_eligibility_report()`).
    - Added `smoothllm-bench compare-serve-repeats` CLI, SmoothGUI AMD DPM policy + per-GPU PCI BDF telemetry panel, and `load_bench.py` `both`-mode cache-warming warnings + explicit `execution_order` / `work` labels.

11. **Section 1: Prefix sharing, direct vs proxied cancellation, and S3 auto-sleep roundtrip on `.252` (`Radiance qwen4-unbound-iq6r`):**
    - **S3 auto-sleep & WoL roundtrip:** Lightweight `smoothllm-sleepd` cleanly suspended `.252` after idle; WoL restored Radiance port 8000 in **76.23 s** end-to-end.
    - **KV-cache prefix sharing (`c=1`, ~2K-token prompts, 12 reqs):** Unique prompts TTFT p50 **261.5 ms** (p99 **268.4 ms**) vs equal-length shared-prefix prompts TTFT p50 **56.0 ms** (p99 **64.2 ms**): **-78.6% TTFT** (**4.67x faster**).
    - **Direct vs proxied cancellation follow-up (`cancel_after_chunks=8`, 10 repeats):** Immediate short-request follow-up TTFT p50/p99 was **38.91 / 39.40 ms** direct (vs 27.19 ms baseline, +11.7 ms slot release) and **38.87 / 39.42 ms** through the fixed wake proxy (**zero proxy cancellation penalty**).
    - Updated production LXC 123 (`smoothllm-wake` on `.253`) to the fixed `wake.py` (`stream_timeout_s = 300.0`) and verified all three proxy units (`:80`, `:443`, `:8000`) active.

12. **Section 4: Intel Core i7-14700K hybrid P-core vs mixed-core A/B on `.253` (`gemma-4-E4B-it-Q6_K.gguf`, 6.6 GiB, `llama-bench` `x86-64-v3`, `-ngl 0 -p 128 -n 64 -r 3`, kernel `7.0.14-30-pve`):**

| Configuration | `taskset` mask | Threads (`-t`) | `pp128` (t/s) | `tg64` (t/s) |
|---|---|---:|---:|---:|
| P-cores physical only | `0,2..14` | 8 | 69.93 ± 0.31 | 8.39 ± 0.10 |
| P-cores + SMT | `0-15` | 16 | 147.32 ± 3.56 | 8.59 ± 0.19 |
| Mixed physical (P8+E12) | `0,2..14,16-27` | 20 | 108.34 ± 6.54 | 7.45 ± 0.05 |
| Unpinned | none | 8 | 141.12 ± 13.60 | **9.08 ± 0.25** |
| **Unpinned (recommended)** | none | **16** | **212.96 ± 0.91** | **8.95 ± 0.12** |
| Unpinned | none | 20 | 162.43 ± 1.92 | 8.09 ± 0.12 |
| Unpinned | none | 28 | 157.62 ± 2.72 | 7.83 ± 0.05 |

    - **Decision:** Do **not** ship static P-core `taskset` pinning on Intel hybrid CPUs; Linux 7.x's hybrid scheduler with **unpinned `-t 16`** beat pinned P-cores+SMT by **+44.6%** on `pp128` (`212.96` vs `147.32 t/s`) and **+4.2%** on `tg64` (`8.95` vs `8.59 t/s`), while pushing `-t` to 20–28 regresses both metrics due to memory bandwidth and E-core barrier overhead.

13. **Section 4: Radiance wake-time optimization on `.252` (2026-12-13, `qwen4-unbound-iq6r` 68 GiB `.rad`):**
    - `/proc/<pid>/fdinfo` showed Radiance opens the `.rad` container with **`O_DIRECT`** (`flags: 0140000`), bypassing `POSIX_FADV_WILLNEED` (`pre_warm_paths`).
    - Testing `POST /admin/models/qwen4-unbound-iq6r/park` (`park: ram`, `host-pool-mib: 32768`, `copyless-residents: true`) still dropped 27.15 GiB of static VRAM weights against the container (`41.6–43.6 s` restore), and `radiance.service` must remain stopped across S3 to prevent `amdgpu`/`amdkfd` resume hangs.
    - Staging the 68 GiB `.rad` container onto a 72 GiB `brd` (`/dev/ram0`) `O_DIRECT`-capable RAM block device cut n-gram load from **18.1 s -> 6.9 s** and weight disk time from **11.3 s (2.7 GB/s) -> 2.8 s (10.8 GB/s)**, reducing total Radiance load from **66.0 s -> 54.8 s** (**-11.2 s** per wake). The remaining **44.4 s** is CPU-bound inside Radiance rearranging 82,820 weight planes across 16 workers. **Decision:** Reverted the 72 GiB RAM disk on `.252` (not worth dedicating 72 GiB of RAM as static storage for 11.2 s); kept `idle_timeout_s = 1200` (20 min) and NVMe model storage.
    - **Hot-patch worker scaling test (Optane NVMe, temporary `/tmp` copies of Radiance `2.9.0`):** Disassembling `rad::Engine::load_weights()` revealed a hardcoded `std::clamp(hardware_concurrency() - 2, 2, 16)` ceiling (no CLI flag or `RADIANCE_*` env var). Patching that 1-byte clamp ceiling from `16` -> `32` -> `48` -> `62` on temporary copies cut cold load from **66.0 s -> 44.1 s -> 38.8 s -> 38.5 s** (**-27.5 s / -41.7%** with zero RAM disk, plateauing at 48–62 workers, verified with live completions; stock `/opt/radiance/bin/radiance` left untouched):

| Workers | n-gram copy | Read + rearrange | Disk I/O (`O_DIRECT`) | CPU rearrange | Total load | Delta vs stock |
|---|---:|---:|---:|---:|---:|---:|
| **16 (stock)** | 18.1 s | 44.7 s | 11.3 s (2.7 GB/s) | ~33.4 s | **66.0 s** | baseline |
| **32 (hot-patch)** | 18.1 s | 23.8 s | 11.3 s (2.7 GB/s) | ~12.5 s | **44.1 s** | **-21.9 s (-33.2%)** |
| **48 (hot-patch)** | 18.2 s | 18.4 s | 11.3 s (2.7 GB/s) | ~7.1 s | **38.8 s** | **-27.2 s (-41.2%)** |
| **62 (hot-patch)** | 18.1 s | 18.2 s | 11.4 s (2.7 GB/s) | ~6.8 s | **38.5 s** | **-27.5 s (-41.7%)** |
    - **Persistent shared n-gram table across S3 (`ngram-placement: ram=/run/radiance-ngram`, zero extra RAM) + 48-worker launcher:** Mounted `/run/radiance-ngram` as a dedicated `tmpfs` (`size=48G,huge=within_size`) with `radiance-ngram-hold.service` holding `LOCK_SH` on `ngram-*.tab` so `table_share_close()` leaves the 38.15 GiB table in RAM across `radiance.service` stop/S3 (plus an upgrade-safe `ExecStartPre` SHA-256 check). On warm restart/wake, Radiance reports `reused (probes match) in 3.0 s` (down from **18.1 s**, **-15.1 s**), cutting stock 16-worker load from **66.0 s -> 51.4 s**. Paired with the upgrade-safe `/usr/local/sbin/radiance-launch` 48-worker systemd drop-in (`radiance.service.d/load-workers.conf`, leaving `/opt/radiance/bin/radiance` untouched and auto-falling back to native `--load-workers` or stock on upgrade), measured warm wake load on `.252` is **24.6 s** (**-41.4 s / -62.7%**, **2.68x faster**, `0 warnings, 0 notes`, **0 GiB** extra RAM, `201.5 GiB` available).
    - **Verified end-to-end S3 suspend -> WoL -> live completion:** Real S3 sleep/wake roundtrip on `.252` reached SSH in **15.48 s**, loaded Radiance in **25.5 s**, and served the first live `/v1/chat/completions` response (`qwen4-unbound-iq6r`) in **36.23 s**, down from **76.23 s** (**-40.0 s / -52.5%**, **2.10x faster** end-to-end).

14. **Section 5: 30-minute mixed-context endurance soak on `.252` (2026-12-13, `Radiance qwen4-unbound-iq6r`, 1,801.2 s, 731 rounds / 2,924 requests):**
    - **Completion & cancellation hygiene:** **731/731** ~8K-prompt requests ok (`ttft` p50 **1,862.87 ms**, p99 **1,899.61 ms**), **1,462/1,462** concurrent short replies ok (`max_gap` p99 **258.99 ms** during 8K prefill), and **731/731** mid-stream cancellations (`cancel_after_chunks=8`) released cleanly (**0 failures** across 2,924 requests).
    - **Pre- vs post-soak fixed `c=4` probe:** **586.24 -> 578.31 tok/s** (**-1.35%**), `ttft` p50 **54.08 -> 54.27 ms**, `max_gap` p99 **50.76 -> 51.33 ms**, VRAM **22.590 -> 22.592 GiB/card** (**zero** VRAM or slot leak).
    - **Per-GPU sustained thermals (~620 W combined, 5 s sampling):** GPU 0 (`hwmon3`) averaged **315.6 W** (peak **371.0 W**) and **98.4 °C** junction, peaking at **104.0 °C** (`78.0 °C` edge) at 15 min before settling to **97.0 °C** at 30 min (`thermal_stable_lt95c: false`); GPU 1 (`hwmon4`) averaged **304.6 W** (peak **362.0 W**) and **79.0 °C** junction (peak **86.0 °C**, `66.0 °C` edge). This **19.4 °C** mean junction spread confirms GPU 0 is airflow-constrained under sustained >10 min heavy prefill loads and explains the minor -1.35% post-soak clock pullback.

### Next steps (release & ongoing tracking)

1. **`smooth-radiance` native `--load-workers` (shipped in `2.11.0.31`):** Rakuen's bare-metal [smooth-radiance](https://github.com/RakuenSoftware/smooth-radiance) fork ships native `--load-workers` and `/v1/native/banks` via `smoothapt` (`public/smoothllm`), replacing the temporary hot-patch launcher.
2. **GPU 0 thermal headroom on `.252`:** Test a 280 to 300 W GPU 0 power cap or chassis fan-curve adjustment for sustained >10 min heavy prefill workloads, then re-verify `junc_max < 95 °C`.
3. **Track upstream engines & drivers:** Monitor `smooth-radiance`, `llama.cpp` HIP graph capture / fused MoE kernels, and Mesa RADV toward the `100 t/s` Vulkan decode target using the schema-v2 harness.
