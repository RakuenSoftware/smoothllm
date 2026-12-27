# Power management: S3 idle sleep and wake-on-demand

A dual-GPU bare-metal inference host draws 80 to 150 W at idle. SmoothLLM puts that host into S3 sleep after continuous inactivity and wakes it on the first incoming HTTP, HTTPS, or inference API request.

SmoothLLM splits host sleep readiness from wake triggering so no proxy ever sits in the bare-metal inference path on the GPU host itself.

```mermaid
sequenceDiagram
    participant Client as LAN Client / Aimee
    participant Proxy as smoothllm-wake (Always-On LXC)
    participant Sleepd as smoothllm-sleepd (Host)
    participant GPU as radiance.service + amdgpu

    Note over Sleepd,GPU: Host idle for 15 minutes (0 active TCP, GPU busy <= 5%)
    Sleepd->>Sleepd: enable_wol() on all physical NICs
    Sleepd->>GPU: systemctl stop radiance.service (release 48 GiB VRAM)
    Sleepd->>Sleepd: systemctl suspend (S3)

    Client->>Proxy: HTTPS (:443) or LLM API (:8000)
    Proxy->>Sleepd: WoL MagicPacket (UDP/9 to net2 MAC, single 0.35s probe)
    Note over Sleepd,GPU: Host resumes from S3
    Sleepd->>GPU: Direct AMD DPM sysfs + pre_warm_paths + 1s settle
    Sleepd->>GPU: systemctl start --no-block radiance.service
    Sleepd->>Sleepd: enable_wol() + tuned-adm reapply (concurrent with load)
    Proxy->>GPU: Transparent TCP relay once port accepts
    GPU-->>Client: Normal TLS / SSE stream
```

## Components

1. **On the SmoothLLM host:**
   - **Persistent udev rule:** [71-smoothllm-wol.rules](../packaging/udev/71-smoothllm-wol.rules) matches `ACTION=="add|move"` on `en*`, `eth*`, and `net*` so MagicPacket wake (`ethtool -s <iface> wol g`) and PCI wakeup (`power/wakeup = enabled`) survive systemd interface renaming.
   - **Pre- and post-sleep hooks:** `smoothllm-sleepd.service` runs `smoothllm-power sleep-daemon --config /etc/smoothllm/power.json`. Before `systemctl suspend`, it calls `enable_wol()` on every physical NIC (preventing `r8169` from dropping back to `Wake-on: d`) and stops active units in `stop_services_before_sleep` (default `["aimee-native-smoothinfer.service", "smoothinfer.service", "aimee-native-radiance.service", "radiance.service"]`) so bridges drain before their upstream engine and `amdgpu` and `amdkfd` do not wedge in kernel S3 suspend while holding active AQL queues. In a `finally:` block on wake, it keeps the critical path minimal: it writes the AMD `5 COMPUTE` + `DPM=auto` sysfs profile directly (<10 ms), issues optional non-blocking `POSIX_FADV_WILLNEED` readahead on `pre_warm_paths`, honors `post_resume_settle_s` (default `1.0s`, measured from actual resume time), and launches stopped services with `systemctl start --no-block`. Re-arming WoL and forcing full `tuned-adm` profile re-apply then run concurrently while the inference server loads weights, and per-phase `timings=[...]` are logged to `journalctl -u smoothllm-sleepd.service`.
   - **Web GUI and CLI controls:** Idle timeout (in minutes), `stop_services_before_sleep`, WoL arming, and `smoothllm-sleepd.service` state are configurable via `smoothllm-power` and the SmoothGUI **Power & WoL** panel.
2. **On an always-on LAN node (router, SmoothNAS, Proxmox LXC, or workstation):**
   - **Explicit wake:** `smoothllm-wake send <MAC> --wait <host>:<port>` sends a MagicPacket and blocks until the target port accepts TCP.
   - **Transparent wake proxy:** `smoothllm-wake proxy` holds incoming TCP connections while waking the host, then relays the unmodified byte stream. It works with HTTPS, OpenAI SSE streaming, and SSH without terminating TLS.

## Idle detection guardrails

`smoothllm-sleepd` refuses to suspend whenever any guardrail trips:

- **WoL armed check (`require_wol_armed: true`):** Blocks auto-sleep on a headless host unless MagicPacket WoL is armed on at least one physical NIC.
- **GPU compute activity:** Blocks when `gpu_busy_percent` exceeds `max_gpu_busy_percent` (default **5%**).
- **Watched TCP ports:** Blocks on any established TCP connection to `watched_tcp_ports` (default **22**, **8000**, **8001**, **8080**, **11434**).
- **CPU load:** Blocks when 1-minute load exceeds `max_load_per_core * logical_cpus`.
- **Systemd sleep inhibitors:** Respects active `systemd-inhibit` locks during updates or backups.
- **Resident VRAM awareness (`ignore_vram_residency: true`):** Lets a preloaded inference server sitting idle in VRAM sleep rather than pinning the host awake indefinitely. Set to `false` to block sleep on any VRAM allocation.

## Quickstart

Verify and arm WoL on the SmoothLLM host, then test `smoothllm-sleepd` in dry-run mode before enabling it:

```bash
smoothllm-power status
sudo smoothllm-power enable-wol
smoothllm-power check-idle
smoothllm-power sleep-daemon --config /etc/smoothllm/power.json --dry-run --verbose --once
sudo systemctl enable --now smoothllm-sleepd.service
```

Run the wake-on-demand proxy on an always-on LAN node (example unit in [smoothllm-wake-proxy.service](../packaging/systemd/smoothllm-wake-proxy.service)):

```bash
smoothllm-wake proxy \
  --listen 0.0.0.0:8000 \
  --target 192.168.1.252:8000 \
  --mac a8:a1:59:3f:08:3f \
  --broadcast 192.168.1.255
```

## Hardware qualification notes

- **BIOS/UEFI:** Enable Wake on PCIe / Wake on LAN and disable ErP deep power-down so NIC standby power stays live in S3.
- **NIC selection:** On dual-NIC boards, test which physical port actually wakes the motherboard from S3. On the `.252` reference host, `net2` (`r8169`, `a8:a1:59:3f:08:3f`) wakes reliably from S3 while `net1` (`atlantic`) does not.
- **AMD (`amdgpu` / `amdkfd`):** Stopping resident ROCm/KFD services via `stop_services_before_sleep` before `systemctl suspend` prevents S3 kernel hangs on dual RX 7900 XTX (`gfx1100`). Verified end-to-end across repeated idle-sleep and proxy-wake cycles.
- **NVIDIA (`nvidia-open`):** Enable `nvidia-suspend.service`, `nvidia-resume.service`, and `NVreg_PreserveVideoMemoryAllocations=1` when preserving VRAM allocations across suspend.

## Per-GPU wattage caps and power-efficiency benchmarking

SmoothLLM can set per-GPU power caps safely across AMD (`amdgpu` hwmon `power1_cap`), NVIDIA (`nvidia-smi -pl`), and Intel (`xe`/`i915` hwmon) cards where hardware/driver support is exposed. Caps are strictly bounded by hardware `min_cap_w` and `max_cap_w` (overclocking / exceeding VBIOS limits is rejected), verified by readback, and rolled back atomically across all cards on any partial failure.

### Inspecting, setting, and persisting GPU power caps

Targets can be specified by canonical PCI BDF (`0000:03:00.0`), DRM card (`card0`), architecture target (`gfx1100`, `gfx906`), or `all`:

```bash
# Inspect detected GPUs, current draw, current cap, and safe min/max ranges
smoothllm-power gpu-cap status

# Cap dual RX 7900 XTXs to 210W and an MI50 to 170W, persisting to /etc/smoothllm/power.json
sudo smoothllm-power gpu-cap set gfx1100=210 gfx906=170 --persist

# Restore previous saved caps (or hardware/VBIOS defaults with --default)
sudo smoothllm-power gpu-cap restore --default --persist
```

Persisted caps are stored under `"gpu_power_caps_w"` in `/etc/smoothllm/power.json` and are automatically re-applied on S3 wake inside `smoothllm-sleepd` (since `amdgpu` resets `power1_cap` to VBIOS default across S3 suspend/resume). The same controls are exposed in SmoothGUI (**Power, WoL & GPU DPM** -> **GPU Wattage Caps**) and via `POST /api/v1/power/gpu-cap` (delegated through `smoothllm-hostctl`).

### Directly benchmarking wattage caps (`smoothllm-bench power-sweep`)

To measure throughput, latency, average/peak wattage, temperature, and energy efficiency (`tok/J`) across multiple power caps in a single controlled run (automatically restoring initial caps on exit):

```bash
# Offline llama-bench sweep on RX 7900 XTX (stock vs 250W vs 210W vs 180W)
sudo smoothllm-bench power-sweep \
  --caps stock --caps gfx1100=250 --caps gfx1100=210 --caps gfx1100=180 \
  --model /srv/models/model.gguf \
  -p 512 -n 128 -r 3 \
  -o xtx-power-sweep.json --markdown

# Live Radiance / OpenAI-compatible server sweep across heterogeneous 7900 XTX + MI50
sudo smoothllm-bench power-sweep \
  --caps stock --caps gfx1100=210,gfx906=170 --caps gfx1100=180,gfx906=150 \
  --url http://127.0.0.1:8000/v1 \
  --model qwen4 --engine radiance --profile short_ctx_single -r 3 \
  -o radiance-power-sweep.json --markdown
```

Single runs also accept `--gpu-cap TARGET=WATTS` on `smoothllm-bench run` and `smoothllm-bench managed` (and `gpu_power_caps` in `POST /api/v1/benchmarks/run` / SmoothGUI **Benchmarks**), temporarily applying the cap for the run and restoring it afterward.

## Reducing wake-to-ready latency

When `radiance.service` is stopped across S3, total wake time breaks down into: wake-proxy probe (~0.35 s) + BIOS/kernel S3 resume (~8–15 s) + `smoothllm-sleepd` resume settle (~1 s) + Radiance model load. To inspect and shrink the model-load share:

1. **Check per-phase timings after a wake:**
   ```bash
   journalctl -u smoothllm-sleepd.service -u radiance.service --since "5 minutes ago"
   ```
   `smoothllm-sleepd` logs `timings=[amd_dpm_s=..., pre_warm_s=..., settle_s=..., service_start_s=..., wol_rearm_s=..., tuned_reapply_s=..., total_post_resume_s=...]`.
2. **Keep model weights hot in DDR4 across S3:** S3 preserves all system RAM in self-refresh.
   - For engines using buffered I/O, set `"pre_warm_paths": ["/path/to/models"]` in `/etc/smoothllm/power.json` to issue non-blocking `POSIX_FADV_WILLNEED` readahead on resume.
   - For engines that open containers with **`O_DIRECT`** (such as Radiance 2.9.0, which bypasses the Linux page cache and cannot use `tmpfs` for the container), staging the model on a Linux `brd` RAM block device (`/dev/ram0`) was benchmarked on `.252` (`66.0 s -> 54.8 s`, **-11.2 s**), with the remaining **44.4 s** CPU-bound rearranging 82,820 weight planes across 16 Radiance workers. Because dedicating 72 GiB of RAM as static storage for an 11 s savings is a poor trade-off, `.252` stays on NVMe storage with `idle_timeout_s: 1200` (20 min).
   - **Persistent Radiance n-gram table across S3 + 48-worker load (zero extra RAM):** Instead of duplicating the container, `.252` mounts a dedicated `huge=within_size` `tmpfs` at `/run/radiance-ngram` (`ngram-placement: ram=/run/radiance-ngram`) with `radiance-ngram-hold.service` holding `LOCK_SH` on `ngram-*.tab` across `radiance.service` stop/S3 (plus an upgrade-safe `ExecStartPre` binary-hash check), paired with `/usr/local/sbin/radiance-launch` (`RADIANCE_LOAD_WORKERS=48` via `radiance.service.d/load-workers.conf`). On wake, Radiance reuses the 38.15 GiB n-gram table in **3.0 s** (down from **18.1 s**) and loads weights across 48 workers, cutting total warm load from **66.0 s -> 24.6 s** (**-62.7%**, **0 GiB** extra RAM).
