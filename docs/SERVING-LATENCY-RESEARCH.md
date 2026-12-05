# Serving latency and kernel noise

Status: kernel configuration audit and upstream documentation review; no physical measurements.

## Canonical SmoothKernel config evidence
```
CONFIG_NO_HZ_FULL=y
CONFIG_RCU_NOCB_CPU=y
# CONFIG_RCU_NOCB_CPU_DEFAULT_ALL is not set
CONFIG_CPU_MITIGATIONS=y
CONFIG_TCP_CONG_BBR=y
CONFIG_DEFAULT_BBR=y
CONFIG_NET_SCH_FQ_CODEL=y
CONFIG_NET_SCH_FQ=y
CONFIG_NET_SCH_FQ_PIE=m
CONFIG_RPS=y
CONFIG_RFS_ACCEL=y
CONFIG_XPS=y
CONFIG_NET_RX_BUSY_POLL=y
CONFIG_INFINIBAND=m
CONFIG_INFINIBAND_USER_MAD=m
CONFIG_INFINIBAND_USER_ACCESS=m
CONFIG_INFINIBAND_USER_ACCESS_CORE=y
CONFIG_INFINIBAND_USER_MEM=y
CONFIG_INFINIBAND_ON_DEMAND_PAGING=y
CONFIG_INFINIBAND_ADDR_TRANS=y
CONFIG_INFINIBAND_ADDR_TRANS_CONFIGFS=y
CONFIG_INFINIBAND_VIRT_DMA=y
CONFIG_INFINIBAND_BNXT_RE=m
CONFIG_INFINIBAND_CXGB4=m
# CONFIG_INFINIBAND_EFA is not set
# CONFIG_INFINIBAND_ERDMA is not set
CONFIG_INFINIBAND_HFI1=m
# CONFIG_INFINIBAND_IONIC is not set
CONFIG_INFINIBAND_IRDMA=m
CONFIG_INFINIBAND_MTHCA=m
CONFIG_INFINIBAND_MTHCA_DEBUG=y
CONFIG_INFINIBAND_OCRDMA=m
CONFIG_INFINIBAND_QEDR=m
CONFIG_INFINIBAND_USNIC=m
# CONFIG_INFINIBAND_VMWARE_PVRDMA is not set
CONFIG_INFINIBAND_RDMAVT=m
CONFIG_RDMA_RXE=m
# CONFIG_RDMA_SIW is not set
CONFIG_INFINIBAND_IPOIB=m
CONFIG_INFINIBAND_IPOIB_CM=y
CONFIG_INFINIBAND_IPOIB_DEBUG=y
# CONFIG_INFINIBAND_IPOIB_DEBUG_DATA is not set
CONFIG_INFINIBAND_SRP=m
CONFIG_INFINIBAND_SRPT=m
CONFIG_INFINIBAND_ISER=m
CONFIG_INFINIBAND_ISERT=m
# CONFIG_INFINIBAND_RTRS_CLIENT is not set
# CONFIG_INFINIBAND_RTRS_SERVER is not set
# CONFIG_OSNOISE_TRACER is not set
# CONFIG_TIMERLAT_TRACER is not set
```
Generated config and hardware support must be verified; build profile may override seed.

## Network path
Use existing RSS hardware queues, IRQ affinity, RPS/RFS and XPS where justified by measured contention. RPS introduces IPIs and may be redundant with adequate RSS. Coordinate irqbalance rather than silently override it. Compare NIC interrupt moderation, queue count, GRO and locality individually; retain normal defaults until measured. BBR/FQ may help congested remote serving but cannot accelerate GPU decoding; compare CUBIC and BBR under controlled RTT/loss and concurrency. NAPI busy polling trades CPU and energy for latency; global busy_poll/busy_read affect unrelated applications. Prefer opt-in experiments; socket-specific polling requires application support. No custom proxy or serving API.

## Kernel noise
NO_HZ_FULL, RCU callback offload, workqueue affinity and cpuset isolated partitions address distinct sources of jitter. Full tickless operation is conditional, not a guarantee of zero interrupts. Prefer reversible cpuset partition experiments before boot-time isolation. Preserve housekeeping capacity and NUMA locality; managed IRQ isolation is best effort. Measure with rtla osnoise/timerlat if supported, perf sched and interrupt/softirq counters. Test diagnostic overhead separately. Keep security mitigations enabled; no blanket mitigations=off or disabling watchdogs. Minimize unnecessary services through package selection; retain updates, logging, security and SmoothGUI.

## Experiment protocol
Compare direct upstream server loopback, LAN and controlled WAN emulation from a separate client. Fix model, request schedule, engine, concurrency and output length. Record client TTFT, inter-token arrival, server timing where exposed, p99 latency, throughput, retransmits, NIC drops, softirq time, CPU/GPU utilization and energy. Separate network transport from generation time; streaming chunks need not equal tokens. Run idle and controlled CPU/network/storage contention. Compare baseline, IRQ locality, queue moderation, optional CPU partition, BORE control and congestion control one at a time. No network tuning default without measured benefit and rollback.

## References
- https://www.kernel.org/doc/html/latest/networking/scaling.html
- https://docs.kernel.org/7.2/networking/napi.html
- https://www.kernel.org/doc/html/latest/core-api/housekeeping.html
- https://www.kernel.org/doc/html/v6.17/admin-guide/kernel-parameters.html

No production changes or benchmarks. Security mitigation performance not independently researched in this pass.
