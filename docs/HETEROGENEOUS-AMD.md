# Heterogeneous AMD inference: Radiance and MI50 qualification

Status: engineering plan and acceptance targets (updated 2026-12-20), not a claim of existing physical mixed-architecture qualification. TheRock (`/opt/smoothllm/therock`, `tuples/0.5-amd-therock.json`) is now SmoothLLM's default ROCm runtime and [smooth-radiance](https://github.com/RakuenSoftware/smooth-radiance) (`2.11.0.31`) is the integrated AMD Radiance engine; physical MI50 (`gfx906`) validation remains pending hardware arrival. See [M0 audit §3](M0-AUDIT.md#3-heterogeneous-amd-gfx1100--gfx906-stack-and-blocker-audit) and [ADR-0006](adr/0006-heterogeneous-amd-radiance-qualification.md).

## 1. Motivation and hardware scope

The initial physical development target is a Threadripper 3970X / TRX40, 256 GiB quad-channel DDR4-3600, Optane NVMe and two RX 7900 XTX (gfx1100, 24 GiB each), plus **one ordered MI50 32 GiB (gfx906)**. Validate this card before purchasing two or more. The goal is to prove that cheap additional HBM capacity also contributes useful compute to the same inference instance, not merely that the MI50 can independently run a model.

| Configuration | Physical VRAM | Nominal GPU bandwidth (aggregate) | Status |
|---|---:|---:|---|
| 2x 7900 XTX | 48 GiB | 1.92 TB/s | Existing baseline |
| 2x 7900 XTX + 1x MI50 | 80 GiB | 2.94 TB/s | First mixed target |
| 2x 7900 XTX + 2x MI50 | 112 GiB | 3.97 TB/s | Conditional upgrade |
| 2x 7900 XTX + 3x MI50 | 144 GiB | 4.99 TB/s | Optional extension |
| 2x 7900 XTX + 4x MI50 | 176 GiB | 6.02 TB/s | Potential platform maximum |
| 4x MI50 / 6x MI50 | 128 / 192 GiB | 4.10 / 6.14 TB/s | Alternative homogeneous comparison, not purchase commitment |

Bandwidth is the sum of stock theoretical per-card bandwidth (960 GB/s XTX, 1024 GB/s MI50), not guaranteed usable single-token bandwidth or predicted speed. At equivalent acquisition cost two MI50s supply 64 GiB instead of the 24 GiB of one additional XTX, but thermal, power, software and interconnect costs matter. The user intends to retain two XTXs and start with one MI50; 112 GiB is the likely near-term maximum, while 176 GiB is a potential later expansion, not a prerequisite. Six x8 links are a proposed physical topology; validate bifurcation, slot/link speed, PCIe root complexes, P2P, enumeration, physical risers, power and cooling. Do not equate lane budget with validated six-GPU support.

## 2. Explicit product and performance objectives

- Preserve native gfx906/gfx1100 operation within one supported ROCm userspace, without HSA architecture spoofing, unsafe system-wide overrides or dependence on a legacy runtime for all GPUs.
- Radiance is the accepted AMD-specific engine. Support arbitrary device counts and unequal capacities/architectures, not hard-coded pairs or a TP=3 requirement. Three devices must be a supported topology after qualification.
- Execute resident routed experts on the GPU that holds them. Avoid CPU expert execution and repeated expert-weight transfers in the normal fully resident case. If the model does not fit, expose an explicit memory-tier strategy; benchmark on-demand weight transfer to GPU versus CPU execution rather than assuming either wins. Preserve host embeddings where the model supports it.
- Preserve the existing dual-XTX operator's measured/observed goal of at most ~1 GiB runtime overhead per GPU (3 GiB mixed target, 4 GiB with four GPUs, 6 GiB with six). Separately account for model weights, caches/indexer, recurrent state, MTP/draft weights, allocation alignment and prefill/communication scratch. Extra overhead must be visible and profiled; do not omit it to meet a target.
- Target Q8 KV quality and multiple large contexts, with all routed experts GPU-resident when possible. Avoid reducing KV precision solely to make a plan fit; optional host-backed sparse KV is a research path, not default behavior.
- Deliver native, reproducible SmoothAPT Radiance packages and hardware-aware config generation via the same web deployment and scheduling interface as llama.cpp and Strata. The user should not have to hand-build ROCm, convert weights, edit raw YAML or choose device rank flags to run a qualified configuration.

## 3. Runtime and engine audit, then proof of concept

Audit the actual pinned upstream Radiance source, native kernel/plugin ABI and TheRock target configuration before implementation. Published architecture/specification and community gfx906 projects suggest relevant infrastructure (device-specific kernels, expert placement, profiling, asynchronous transfers), but actual per-device kernel selection, uneven expert partitioning, rank limits, model/quantization coverage, numerical correctness and remote dispatch must be confirmed against source and hardware. Similar claims about Strata's HIP builds and architecture mixing require separate version-specific checks; do not assume capabilities of community forks are in upstream releases.

### Stage A: hardware, compiler and ABI qualification

- Start from the existing pinned SmoothLLM ROCm 10.2 stack and qualified gfx1100 tuple. Determine which HIP/ROCr/LLVM/rocBLAS/Tensile/RCCL libraries and code objects support gfx906 in the exact TheRock revision; use a reproducible experimental package variant if needed. Restore compatible architecture targets or vector kernels, not unavailable hardware BF16/FP8/matrix instructions; native instruction support cannot be added by software. Check relevant redistribution licenses.
- Boot on the three-card reference host only when hardware is available. Verify PCI identities/architectures, HBM capacity, firmware, link width/speed, BAR mappings, temps/fans, clocks, safe configured power limits and Linux driver operation. Check HBM stability, error reporting and sustained workload; do not overclock or disable protections. Passive MI50 cards require adequate directed cooling and properly rated power/risers. Hardware configuration is the operator's responsibility.
- Run same-process HIP allocation, kernel execution (FP16/FP32 and required quantized paths), graphs/queues, async copy/events, atomics as needed, and ABI audit on each target. Compare native results with references; test simultaneous operation without architecture spoofing. Enumerating all cards or compiling is not enough.
- Build a P2P matrix for every GPU pair (both directions) and measure latency for small activations, sustained transfers, collectives and pinned host staging, while other cards load. Detect topology/NUMA and supported peer atomics/copy/visibility. Prefer tested direct P2P, retain a measured fallback for unsupported links. Preserve IOMMU/ACS/security defaults, using qualified system policy only.
- Qualify gfx906-only Radiance, then mixed builds; use one compiler/runtime distribution with appropriate native architecture code objects. Where required operations cannot execute on gfx906, identify explicit alternate kernels or prohibit that operation for this rank.

### Stage B: kernel selection and uneven placement

Implement or extend per-device architecture capability records, plugin dispatch, architecture-specific layout/packing, tuning/cache keys, per-device allocator and measured available-memory reporting. Keep a safe generic fallback only if actually supported for a required operation. Reject any plan missing kernels or allocating beyond a single device. Use topology/device identity rather than rank index assumptions.

Start software tests on the existing two XTXs: emulate asymmetric VRAM caps and mock heterogeneous devices to exercise planner validation and cache invalidation; test non-divisible expert counts, arbitrary EP group sizes, cancellation, fallback, migration and memory accounting. These establish software correctness, not Vega execution. Test actual gfx906 kernels after the MI50 arrives.

Establish simpler homogeneous and heterogeneous baselines (single-device, two XTXs, MI50 alone, layer split and mixed all-device execution where legal) before optimizing. Conventional TP3 may be incompatible with attention head, channel or expert partition shapes. Do not let TP3 be the proof-of-concept requirement: preserve independent execution groups and explicit compatibility constraints.

### Stage C: independent trunk/expert execution groups

The intended reference topology is TP2 for attention/recurrent/shared trunk on RDNA3, and EP3 for routed experts across both XTXs plus MI50. On expansion EP4/EP5/EP6 should be natural extensions. Actual placement may use additional devices for trunk/cache if benchmarked faster and supported. Keep the hardware design generic for unequal GPU pools, including same-vendor generations and capacity differences; cross-vendor single-model execution is research only.

```mermaid
flowchart TD
    R0["7900 XTX 0: trunk / KV / hot experts"] <--> R1["7900 XTX 1: trunk / KV / hot experts"]
    R0 <--> D["Device-side routing + async expert dispatch/gather"]
    R1 <--> D
    D <--> V["MI50: resident routed experts"]
    D <--> R0
    D <--> R1
    H["Host DDR4: PLE / optional cold tiers"] -. "explicit staging policy" .-> D
```

For each MoE layer: route on the owning device(s); group activated experts by executing device; send activations and routing metadata, run native quantized kernels concurrently, gather/weight outputs and synchronize only as dependency requires. Use persistent buffers, async queues/streams, reusable events, batched dispatch and direct P2P where reliable. Avoid per-layer CPU readback of routing IDs and host-driven launch barriers on the critical path. Where a host fallback is unavoidable, measure it and expose its costs. Weight layout repacking is architecture- and quantization-dependent; relocation must preserve correctness and account for temporary duplicates.

Implement explicit layout-aware expert distribution with unequal per-device memory budgets, no divisibility assumption for expert ownership, capacity reconciliation and measured device compute/bandwidth, not just proportional VRAM. Profile workload-specific routing frequency and consider replication of hot experts, topology cost, queue balance and batch reuse. Static deterministic placement first; later dynamic expert migration/prefetch/replication with bounded staging and safe eviction. Do not assign experts fixed precision based only on frequency: if mixed quantization is considered, evaluate model quality and tensor sensitivity separately.

For nonresident experts, compare GPU execution after transfer, CPU execution as a deliberate fallback, prefetch and residency policy. For fully resident target profiles, no host expert-weight transfers in steady decode. GPU execution of resident experts communicates activations, reducing bytes relative to transferring full expert weights but potentially incurring substantial dispatch latency; measure on actual topology before claiming speedup.

### Stage D: long context, speculation and shared resources

Map Q8 caches and associated index structures to legal devices with bounded per-device overhead and correct attention results. Preserve independent slots, prefix reuse, long-context decode, MTP/speculative verification and prompt processing. Experiment with indexer quantization independently of KV precision and, for sparse attention only, host-backed cold KV plus GPU block cache if exact selection and latency permit; dense/recurrent architectures have different requirements. Do not assume a future model's geometry or native context support.

Use measured profiles to tune placement, batching and prefill. Validate multiple concurrent requests and auxiliary model residency through managed scheduler; no contention/oversubscription surprise. Include six slots and high occupied-context tests, not only synthetic tiny prompts.

## 4. Initial capacity target and expansion path

First major validation milestone: current Qwen4 35B at Q8 weights with **six independent 512K slots, Q8 KV (3,145,728 aggregate tokens)** on 80 GiB. Keep PLE embeddings in host RAM if applicable and all experts GPU-resident. The current Q6, four 256K slot setup is the matched baseline. Target quality/context improvement even if throughput is comparable; validate numerical quality and performance separately.

Illustrative budget based on the previously discussed 35B backbone and ten conventional attention KV layers, two KV heads of dimension 256, Q8_0 (8.5 bits/weight including block scales):

| Allocation | Estimated VRAM |
|---|---:|
| Main model: 35B parameters at Q8_0 | 34.6 GiB |
| Base KV: 6 x 524,288 tokens | 31.9 GiB |
| Target engine/runtime reserve | 3.0 GiB |
| Total nominal | 69.5 GiB |
| **Nominal residual** | **10.5 GiB** |

Model weights = parameter count x effective bits / 8 / 2^30. Base KV = layers x (K+V) x KV heads x head dim x cache bytes per value x tokens. These are planning estimates, **not an exact allocation or guaranteed spare capacity**. PLE, sparse attention indexer, MTP/draft module, recurrent states, buffers, driver reservations and fragmentation may differ or reduce the residual. Some are not included in the base calculation or in the 1 GiB/GPU observed overhead; measure separately with actual model tensor metadata and backend allocations. Each device must fit its own tensors/caches/scratch; total free VRAM is not interchangeable. Use Q8-equivalent supported engine quantization, check actual effective precision/layout, and verify native maximum context and quality rather than assuming theoretical memory implies useful context.

Use the residual for secondary model(s) only after confirming legal placement and stable memory margin: e.g. an 8B Q8 or smaller helper, embedding/reranking model or other workload with its own weight/cache/overhead. Avoid oversubscription. Reserve contiguous space on a compatible device intentionally where needed; per-device admission and performance benchmarking rather than simply allocating all 10.5 GiB. Multiple engines may compete for bandwidth; expose and measure that tradeoff through the GUI.

### Future Qwen Air / comparable 100–125B MoE

The intended longer-term workload is high-quality fast inference for a hypothetical next Qwen Air (~100–125B backbone), four 512K Q8 context slots or two 1M Q8 slots; both are 2,097,152 total tokens. Flash-Next-like architecture is a proxy, not an announced Air specification. The 112 GiB four-GPU target, with 4 GiB overhead and illustrative 27.8 GiB for 2M Q8 context including estimated indexer storage, leaves 80.2 GiB for main weights. Model-specific MTP and extra buffers may reduce this.

| Backbone size | Q6_K (6.5625 bpw) weights | Total with 27.8 GiB context + 4 GiB runtime | Practical implication |
|---|---:|---:|---|
| 100B | 76.4 GiB | 108.2 GiB | Nominal fit at Q6 |
| 105B | 80.2 GiB | 112.0 GiB | Nominal cutoff before extras |
| 110B | 84.0 GiB | 115.8 GiB | Mixed Q5/Q6 or cache optimization |
| 125B | 95.5 GiB | 127.3 GiB | Q5-class or selected offload/architecture improvements required |

At 125B the effective weight budget is about 5.51 bpw at 112 GiB; even 5.5 bpw before extra tensors leaves almost no margin. At 176 GiB, the analogous budget is 142.2 GiB (6 GiB runtime + 27.8 GiB context), sufficient in principle for the ~123.7 GiB of 125B Q8_0 main weights. Actual model, architecture, native quantization and cache geometry are unknown. Host RAM (256 GiB) can back PLE embeddings and cold/prefix cache where supported. No assumption that host-backed KV is free or as fast as GPU-resident KV.

Flash-Next and other larger MoEs are useful scaling/architecture test cases before Air exists. DeepSeek and GLM-class large MoEs are exploratory where memory/quantization/quality and supported kernels permit; MiniMax-class large model/attention requirements are not the primary target. Do not trade high precision, all-expert residency and responsiveness for parameter count alone.

## 5. Go/no-go validation for buying additional MI50s

| Gate | Acceptance |
|---|---|
| Hardware and runtime | Native gfx906 and gfx1100 in one HIP process; clean ABI; HBM, kernel correctness, links, power and thermals validated |
| Device communication | Measured P2P/host fallback on all pairs; stable transfers and capability-aware routing |
| Model correctness | 3-repeat determinism where expected, reference logits/output tolerances (precision-aware), no missing/native-invalid ops, no correctness regressions |
| Unified execution | One inference instance uses all three devices for actual computation, unequal budgets; no silent CPU execution or repeated weight transfers in resident target |
| Runtime overhead | Aim at most 1 GiB/GPU, measure transient peak and explain excess, all additional caches/model components explicit |
| Baseline comparison | Same Q6 weights/cache/occupied context/flags/power vs dual XTX; compare single-stream, four-stream and prefill performance. Proposed minimum initial targets: >=90% of single-stream baseline, >=100% aggregate at four streams, >=85% prefill; development goals 120–140%, 130–150%, 100–120% respectively. These are targets not evidence; evaluate context/quality/capacity benefit and actual bottlenecks. |
| First useful profile | Q8 main weights, six 512K Q8 KV slots, no host expert execution, adequate margin/actual per-device fit, verified functional long contexts |
| Auxiliary residency | If resources permit, secondary model runs under shared scheduler without primary OOM or unacceptable contention |
| Stability | Target 24-hour sustained workload, mixed context and concurrency, cancellation/recovery, safe temps/power, sleep/wake |
| Product integration | Reproducible signed package installation through SmoothAPT; placement, deployment, scheduling and observation via SmoothGUI |

Measure matched configurations of one XTX, dual XTX, MI50 alone, all three heterogeneous (and independent-engine use) with Radiance, llama.cpp and Strata where compatible. Benchmark Qwen4 35B Q6 (4 x 256K baseline), Q8 and 6 x 512K target, then larger model. Record actual source/quantization, speculation disabled and enabled separately, cache occupancy, TTFT/ITL, decode/prefill, per-stream and aggregate throughput, hit/miss and bytes, power/energy, correctness and agentic completion. Preserve existing published dual-XTX results as historical evidence, not an assumed performance target for a different configuration.

The second MI50 purchase is a decision gate after these results establish that heterogeneous compute is useful; simply producing tokens from an independent MI50 is insufficient. If mixed execution remains slower than acceptable, profile dispatch/batching/topology, compare independent model servers and simpler layer splitting, and report tradeoffs without overstating benefits. Expansion beyond four GPUs is conditional on further hardware and memory needs. No speculative tokens/sec estimates or nominal VRAM fit are release guarantees.

## 6. Patch and release strategy

1. Source audit/upstream capability inventory and version pins; record missing gfx906 runtime/library and kernel paths, actual model coverage and patch need.
2. Isolated TheRock/runtime build qualification; prove native same-process execution and topology before invasive engine modification.
3. Per-device kernel resolution and asymmetric budgets; unit/mock tests, homogeneous regression; hardware validation of gfx906.
4. Mixed-rank correctness and placement baseline, independent TP/EP groups, device-side async dispatch/gather, real EP3.
5. Profile and optimize expert placement, decode/prefill, long context, MTP and concurrent operations; compare with baselines.
6. SmoothAPT packages, SmoothGUI per-device placement/resource scheduling, hardware qualification tuples, published benchmark raw data and runbook.
7. Upstream useful changes and track patchset against pinned releases; extend to EP4/EP5/EP6 as actual cards become available.

Software CI builds and unit tests are useful before hardware arrives but cannot advance a physical tuple to qualified. Keep current production tuple stable until the existing release gates and mixed-hardware soak pass; separate experimental from stable. Maintain reproducibility and reversibility throughout.
