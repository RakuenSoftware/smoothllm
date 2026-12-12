# Who waits for the second answer?

On four Ryzen 7 7840HS cores, `llama-server` finished two Q8 replies in **36.26 ms** when both requests arrived together. Sending them one at a time took **54.29 ms**. The first complete answer went the other way. It arrived in 27.14 ms alone and 35.64 ms with company.

On eight cores the first answer took about 25 ms either way. The pair went from 50.00 to 25.65 ms. For this workload, testing one user would have missed most of what the extra cores bought the second.

These are CPU results from a CachyOS development machine on 12 December 2026. The model was small enough to finish a reply in the time between two keystrokes. The experiment measures complete HTTP replies. It says nothing about when the first word appeared.

## Hold the work fixed

Two prompts were ready at the start. In the serial case the client held the second until the first reply arrived. In the concurrent case two workers each sent one request. The clock started at the earlier send. Both columns for each mode give medians in milliseconds over 24 pairs. The first reply can come from either prompt.

| Weights | Cores | Batch threads | First, serial | Both, serial | First, concurrent | Both, concurrent |
|---|---:|---:|---:|---:|---:|---:|
| [Q8_0](../bench/experiments/cpu-q8-2026-12-12.csv) | 2 | 2 | 42.50 | 85.61 | 53.97 | 54.52 |
| Q8_0 | 4 | 4 | 27.14 | 54.29 | 35.64 | 36.26 |
| Q8_0 | 8 | 4 | 27.32 | 56.04 | 36.44 | 36.87 |
| Q8_0 | 8 | 8 | 24.93 | 50.00 | 25.14 | 25.65 |
| [FP32](../bench/experiments/cpu-f32-2026-12-12.csv) | 2 | 2 | 113.76 | 228.52 | 200.66 | 201.91 |
| FP32 | 4 | 4 | 99.97 | 200.62 | 128.39 | 130.23 |
| FP32 | 8 | 4 | 100.06 | 200.19 | 129.96 | 131.03 |
| FP32 | 8 | 8 | 98.84 | 197.91 | 109.61 | 111.54 |

The useful comparison for an operator is between the two eight-core rows for each model. The server had the same CPUs and `-t 8` in both. Changing only `-tb 4` to `-tb 8` brought the Q8 pair down from 36.87 to 25.65 ms. The FP32 pair went from 131.03 to 111.54 ms. Record both thread settings when looking for a regression.

The [matrix experiment](CPU-WEIGHT-REUSE.md) could force two inputs through the same loop. Here the client could only submit them together. Both requests occupied different slots and their client timings overlapped. The test did not trace individual kernels or count memory reads. It cannot say how much time sharing weights saved.

## Give the first request a head start

In the [four-core Q8 follow-up](../bench/experiments/cpu-stagger-2026-12-12.csv) the client sent the first request immediately and delayed the second. Each row covers twelve pairs. Each user's wait starts at their own send. The last column starts at the earlier send. Medians need not add.

| Actual gap, ms | First user's wait, ms | Second user's wait, ms | Time to both replies, ms |
|---:|---:|---:|---:|
| 0.11 | 35.19 | 35.67 | 35.76 |
| 5.13 | 33.95 | 34.48 | 39.61 |
| 10.13 | 32.23 | 33.07 | 43.19 |
| 15.16 | 32.07 | 32.73 | 47.88 |
| 20.15 | 29.11 | 29.45 | 49.62 |
| 25.15 | 27.61 | 27.70 | 52.85 |
| 30.13 | 26.62 | 26.90 | 57.03 |
| 40.16 | 26.89 | 27.76 | 67.90 |

At a requested gap of 25 ms every pair overlapped. At 30 ms none did. By then the first user already had an answer. Holding the first request to form a batch would introduce a delay this experiment never charged. Leave it out of the default.

## Repeat the test

The [runner](../bench/experiments/cpu_requests.py) needs Linux, Python 3.11 or later, `taskset` and eight available physical cores for the main sweep. It takes one logical CPU per physical core from the process's allowed set. Only the server gets that mask. The local client shares the machine. Clocks and background work were uncontrolled. The host ran `7.3.3-1-cachyos` with `amd-pstate-epp`, `powersave` and `balance_performance`.

Use the Ubuntu x64 archive from [llama.cpp b13171](https://github.com/ggml-org/llama.cpp/releases/tag/b13171) and the [TinyLlamas files](https://huggingface.co/ggml-org/models/tree/main/tinyllamas). The upstream file name says 15M. This build's `llama-bench` reported 24.41 million parameters for both files. Identify them by digest.

| File | SHA-256 |
|---|---|
| `llama-b13171-bin-ubuntu-x64.tar.gz` | `9dfd06783e12d2d03db426fa77497f380acea847b8b3ce1c24b9d6b11b401e9b` |
| `stories15M-q8_0.gguf` | `2eda49203f2f044f3dddf29a7dd7cc861ef5a0340f518a19613d73ba6d9c06b6` |
| `stories15M.gguf` | `61b50d457809a5194818fd22e6724b456cd7bb9a6264c52c8110684c53f3704a` |

From the repository root, set `server` to the extracted `llama-server` path and `models` to the directory holding both GGUFs. The runner starts a loopback server without authentication. Use an isolated test host. The server exits after each block.

```bash
python3 bench/experiments/cpu_requests.py "$server" "$models/stories15M-q8_0.gguf" > q8.csv
python3 bench/experiments/cpu_requests.py "$server" "$models/stories15M.gguf" > f32.csv
python3 bench/experiments/cpu_requests.py --stagger "$server" "$models/stories15M-q8_0.gguf" > delays.csv
python3 bench/experiments/summarize_cpu_requests.py q8.csv f32.csv delays.csv
```

The runner uses two slots, no GPU layers and no prompt cache. Each five-token prompt gets 64 greedy tokens with early termination disabled. The loader warned about two special-token IDs and capped the slot context at 128. Every measured reply fit. Each server warmed up with one serial and one concurrent pair. Four starts per configuration reversed the sweep order on alternate passes. The stagger test used six starts and reversed the delay order within each.

The [summary check](../bench/experiments/summarize_cpu_requests.py) groups output hashes by prompt. Across 960 measured replies each prompt produced one text digest per format. The formats produced different text. These timings cannot establish equal answer quality.

For the next run, replay actual arrival times with the deployed model. Measure the first visible text as well as the last byte. If the second request usually arrives after the first has finished, the two-user numbers have little bearing on that installation.
