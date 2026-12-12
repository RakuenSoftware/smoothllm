# Two inputs, one pass through the weights

On four physical cores of a Ryzen 7 7840HS, two passes over a 128 MiB matrix took **5.94 ms**. Reading each row once and using it for both inputs took **3.02 ms**. Repeating the test gave 6.26 and 3.25 ms. On one core the faster version changed between runs.

Both inputs were ready at the start. A server that waits for the second request makes the first user pay for that wait. The [two-request follow-up](CPU-REQUESTS.md) measures who waits when both requests arrive together and when the second arrives later.

## What the two passes cost

The [test program](../bench/experiments/weight_reuse.c) computes two matrix-vector products. Both use the same FP32 weights. The first version enters an OpenMP parallel region for each input. The second keeps the workers in one parallel region but still reads the matrix twice. The third uses each weight for both products in the same loop. All three must agree on every output element. Small integer inputs keep the sums exact.

The [12 December 2026 measurements](../bench/experiments/weight-reuse-2026-12-12.json) used CachyOS on a machine with 16 MiB of L3 cache. Times below are milliseconds for **both** outputs. Each cell gives the median from the first sweep followed by the median from the second.

| Matrix | Physical cores | Two parallel regions | One region, two passes | One region, one pass |
|---|---:|---:|---:|---:|
| 128 MiB | 1 | 8.715 / 8.769 | 8.730 / 8.689 | 8.995 / 8.507 |
| 128 MiB | 4 | 5.915 / 6.157 | 5.937 / 6.260 | 3.024 / 3.254 |
| 128 MiB | 8 | 5.913 / 6.154 | 5.857 / 5.994 | 3.204 / 3.112 |
| 8 MiB | 4 | 0.061 / 0.079 | 0.059 / 0.078 | 0.049 / 0.064 |

Keeping the team together left most of the time in the two passes. On four cores the single pass delivered 1.96 and 1.92 times the throughput of two passes with the same team. At 8 MiB the ratios fell to 1.21 and 1.23. The smaller matrix fits in L3 by size. No hardware counters measured its residency. The single pass also removes a barrier and changes the arithmetic the compiler can schedule.

Eight cores barely moved the two-pass result on the larger matrix. That leaves an experiment worth running on the [Threadripper host](CPU-TOPOLOGY-RESEARCH.md). Hold the request trace fixed and give decode fewer cores. Measure whether prompt processing uses the spare capacity and whether the longest pause in each answer grows.

## The wait policy result didn't hold

On eight cores the 8 MiB single pass took 229 and 165 µs in the default sweeps. With [passive waiting](../bench/experiments/weight-reuse-passive-2026-12-12.json) it took 30 and 32 µs. The default runs all came first.

The [follow-up](../bench/experiments/wait-policy-2026-12-12.json) alternated the policies in four A/B/B/A blocks. Each invocation started a fresh process. The median of eight process medians was **46.61 µs** at the default and **46.68 µs** with passive waiting. The default process medians ranged from 24 to 162 µs. This test gives no reason to change the distribution's OpenMP environment.

## Repeat the experiment

From the repository root on Linux with Python 3.11 or later and GCC with OpenMP support, run the [matrix sweep](../bench/experiments/weight_reuse.py) and the [wait policy comparison](../bench/experiments/wait_policy.py). Use a shell without existing OpenMP overrides. The programs compile in a temporary directory and restrict affinity to the child workloads. The last command needs eight available physical cores.

```bash
python3 bench/experiments/weight_reuse.py > default.json
OMP_WAIT_POLICY=PASSIVE python3 bench/experiments/weight_reuse.py > passive.json
python3 bench/experiments/wait_policy.py > interleaved.json
```

The sweep selects up to eight cores from the process's allowed CPU set. It also tests sibling threads where available. Each process warms all three variants and runs every ordering twice. Forward and reverse core sweeps give 24 samples per cell. The 8 MiB matrix has 512 rows and the 128 MiB matrix has 8,192. Both have 4,096 columns. The host used `amd-pstate-epp` with `powersave` and `balance_performance`. Clocks and background activity were uncontrolled.

## The inference test

Use an unmodified engine with a dense CPU model first. Compare two independent single-request runs with two simultaneous streams sharing a model. Match the prompts, output tokens and total CPU set. Check the engine's actual batch sizes. If it already combines both inputs, the opportunity may already be spent.

Then stagger the second arrival. Record completion time for the first user as well as total verified tokens per second. Repeat with a quantized model and a mixture of experts. Two tokens routed to different experts may share little of the work. The figures above cover dense FP32 arithmetic only.

Keep the engine setting only if more replies meet the [serving deadlines](PERFORMANCE-PLAN.md#how-much-work-finishes-on-time). A faster pair can still cost the first user time.
