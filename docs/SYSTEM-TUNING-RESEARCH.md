# System tuning and measurement research

Status: documentation research, no physical measurements.

## TuneD and systemd
Debian Trixie TuneD already provides throughput-performance, accelerator-performance (CPU idle latency constraint), latency-performance, hpc-compute and CPU partitioning. Reuse these mechanisms rather than introduce a tuning daemon. Candidate SmoothLLM profiles: general, dedicated performance, efficiency. Inspect actual inherited settings before packaging; avoid inheriting aggressive dirty ratios, blanket readahead, affinity or power settings without tests. Package profiles in /usr/lib/tuned/profiles, preserve administrator overrides in /etc/tuned/profiles. Test profile switching and rollback. SmoothGUI selects system profiles only.

Separate BORE scheduling, CPU frequency/EPP and PM QoS idle latency experiments. Measure idle power, sustained wall energy, temperatures, CPU dispatch and GPU gaps. Restricting deep idle states can increase heat and reduce boost headroom. No universal default before evidence.

Systemd CPUAffinity/NUMAPolicy/NUMAMask and cgroup AllowedCPUs/AllowedMemoryNodes support optional administrator-defined service placement without modifying applications. Affinity is not reservation; cpuset restrictions require coordinated housekeeping policies. Avoid hard-coded CPU IDs, global pinning, hard memory caps and aggressive OOM policies. PSI monitoring does not automatically make applications pressure-aware. Test normal user-launched applications as well as services.

## Measurement tools
Use hwloc/lstopo, lscpu, numactl, PCI sysfs and lspci for topology; STREAM or equivalent for sustained host bandwidth; ROCm Bandwidth Test for AMD host/device and peer transfers; CUDA bandwidth and peer tests and Intel Level Zero benchmarks where available. Record actual peer capability, direction, buffer size, pinned/pageable memory, NUMA node and concurrent transfer behavior. Do not infer direct P2P from PCI topology alone. Use perf sched/stat, tracefs and vendor profilers to distinguish runnable delay, CPU wakeup, GPU submission and fence waits. DRM tracepoints do not necessarily capture proprietary NVIDIA or KFD compute paths; validate coverage. Measure profiling overhead and collect end-to-end inference without tracing as control.

## Experiment order
1. Stock TuneD balanced vs throughput vs accelerator profiles, fixed engine/model and hardware.
2. Isolate governor/EPP and PM QoS effects; compare BORE matched builds when available.
3. Compare NUMA local/preferred/interleave/default policies, host bandwidth and GPU transfers.
4. Compare THP/mTHP, reclaim and file cache under cold/warm model loading and controlled pressure.
5. Test optional CPU partitioning only if traces show scheduling interference.
6. Validate selected settings across CPU, GPU and hybrid workloads and other hardware; reject regressions in correctness, stability or energy objective.

No application orchestration, tensor placement or custom inference API. No profile implementation or hardware tests in this pass.

## References
- https://manpages.debian.org/trixie/tuned/tuned-profiles.7.en.html
- https://manpages.debian.org/trixie/tuned/tuned-profiles-cpu-partitioning.7.en.html
- https://manpages.debian.org/trixie/systemd/systemd.resource-control.5.en.html
- https://ubuntu.com/server/docs/explanation/performance/perf-tune-affinity-numa/
- https://github.com/ROCm/rocm_bandwidth_test
- https://docs.kernel.org/power/pm_qos_interface.html
