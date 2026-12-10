# System tuning and measurement research

SmoothLLM reuses Debian Trixie TuneD rather than introducing a custom tuning daemon. Packaged profiles live in `/usr/lib/tuned/profiles`, preserving administrator overrides in `/etc/tuned/profiles`, and SmoothGUI selects system profiles only.

## Settled TuneD and sysfs findings (2026-12-10)

- **Packaged profiles:** `smoothllm-general`, `smoothllm-performance`, and `smoothllm-efficiency` are shipped in `smoothllm-tuned-profiles`.
- **Measured wins in `smoothllm-performance`:**
  - **`amdgpu` `5 COMPUTE` + `DPM=auto`:** Preserves dynamic SCLK boost on lockstep `tp=2` Radiance (**+8.4%** over `DPM=high`, **680.4 tok/s** at `c=8`). Re-applied automatically by `smoothllm-sleepd` after S3 resume.
  - **`force_latency=10` (PM QoS C-state cap):** Cut Radiance `c=8` TTFT `p50` by **-6.3%** (`76.92` to `72.08 ms`). Kept strictly in `smoothllm-performance` so idle profiles retain deep C6 power savings.
- **Measured neutral (kept default):** `THP=always` vs. `madvise` on 55.86 GiB hybrid offload (`-0.26%`), `preempt=lazy` vs. `full` (`-0.21%`), Optane read-ahead (`512`/`4096`/`16384 KiB`, all `2.53 GiB/s`), and `net1` 10GbE interrupt coalescing (`16us` vs. `112/510us`).

## Systemd placement and measurement rules

Systemd `CPUAffinity`, `NUMAPolicy`, and cgroup `AllowedCPUs` let administrators scope services without modifying inference engines. Never hard-code CPU IDs, apply global pinning, or set aggressive OOM caps.

Verify topology and transfers with `smoothllm-diag topology`, `lscpu`, `numactl`, and vendor peer-bandwidth checks rather than inferring direct P2P from PCIe trees alone. Always run end-to-end inference without tracing as a control when profiling with `perf` or DRM tracepoints.

## References

- [Debian Trixie `tuned-profiles(7)`](https://manpages.debian.org/trixie/tuned/tuned-profiles.7.en.html)
- [Debian Trixie `systemd.resource-control(5)`](https://manpages.debian.org/trixie/systemd/systemd.resource-control.5.en.html)
- [Linux PM QoS interface](https://docs.kernel.org/power/pm_qos_interface.html)
- [ROCm Bandwidth Test](https://github.com/ROCm/rocm_bandwidth_test)
