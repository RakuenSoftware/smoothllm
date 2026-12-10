# Wake-on-LAN, Idle Auto-Sleep, and Wake-on-Use

Power management is a first-class feature of SmoothLLM: a high-wattage multi-GPU bare-metal LLM host should sleep automatically when idle and wake seamlessly when called on.

## Architecture

SmoothLLM separates **host sleep/WoL readiness** from **wake-on-demand triggering**, keeping the bare-metal inference host free of mandatory inference-path proxies:

```mermaid
flowchart LR
  C[Client / App] --> P[smoothllm-wake proxy on always-on LAN node]
  P -- "1. WoL MagicPacket (UDP/9) if asleep" --> H[SmoothLLM Host NIC]
  P -- "2. Transparent TCP forward once awake" --> S[llama-server / vLLM]
  D[smoothllm-sleepd] -- "Suspend after continuous idle" --> H
```

1. **On the SmoothLLM host:**
   - [71-smoothllm-wol.rules](../packaging/udev/71-smoothllm-wol.rules) persistently arms MagicPacket WoL (`ethtool -s <iface> wol g`) and PCI device wakeup (`power/wakeup = enabled`) on physical wired Ethernet NICs (`en*`, `eth*`, `net*`).
   - `smoothllm-power status` inspects physical NIC MACs, WoL armed state, `/sys/power/state`, `mem_sleep`, and active systemd sleep inhibitors.
   - `smoothllm-sleepd.service` (`smoothllm-power sleep-daemon --config /etc/smoothllm/power.json`) monitors continuous idle state, stops any active GPU/inference services listed in `stop_services_before_sleep` (default `["radiance.service"]`) before `systemctl suspend` to prevent `amdgpu`/`amdkfd` S3 suspend wedges, and restarts them in a `finally:` block on wake.
   - Idle timeout (displayed in minutes), `stop_services_before_sleep`, WoL arming, and `smoothllm-sleepd.service` enable/disable are also configurable directly from the SmoothLLM Web GUI (**Power & WoL**).
2. **On an always-on LAN node (router, SmoothNAS, Raspberry Pi, or client):**
   - `smoothllm-wake send <MAC> --wait <host>:<port>` wakes the host explicitly and blocks until the target port accepts connections.
   - `smoothllm-wake proxy --listen 0.0.0.0:8080 --target <host>:8080 --mac <MAC>` listens transparently on TCP; when a request arrives while the SmoothLLM host is asleep, it sends a single-flight WoL MagicPacket, holds the connection until the host resumes, and forwards the raw TCP stream unmodified (compatible with HTTP, SSE streaming, OpenAI API, Ollama, and SSH).

## Idle Detection & Safety Guardrails

`smoothllm-sleepd` refuses to suspend the host whenever any of the following hold:

- **WoL guardrail (`require_wol_armed: true`):** refuses to auto-suspend a headless host unless MagicPacket WoL is confirmed armed on at least one physical NIC.
- **Active GPU compute:** `gpu_busy_percent` exceeds `max_gpu_busy_percent` (default `5%`).
- **Active inference or admin TCP connections:** established TCP connections on `watched_tcp_ports` (default `22`, `8000`, `8080`, `11434`).
- **CPU load:** 1-minute load average exceeds `max_load_per_core * logical_cpus`.
- **Active systemd sleep inhibitors:** updates, backups, or explicit `systemd-inhibit` locks.
- **Resident VRAM awareness:** `ignore_vram_residency` defaults to `true` in `/etc/smoothllm/power.json` so a preloaded `llama-server` or `vLLM` model sitting idle in VRAM does not prevent sleep (set to `false` if you want any VRAM allocation to block sleep).

## Quickstart

### 1. Verify and arm WoL on the SmoothLLM host

```bash
smoothllm-power status
sudo smoothllm-power enable-wol
smoothllm-power check-idle
```

Test the sleep daemon in dry-run mode first, then enable `smoothllm-sleepd.service`:

```bash
smoothllm-power sleep-daemon --config /etc/smoothllm/power.json --dry-run --verbose --once
sudo systemctl enable --now smoothllm-sleepd.service
```

### 2. Wake on demand from another LAN node

```bash
# Direct wake + wait for llama-server
smoothllm-wake send aa:bb:cc:dd:ee:ff --wait 192.168.1.50:8080 --timeout 90

# Or run the transparent wake-on-demand TCP proxy
smoothllm-wake proxy \
  --listen 0.0.0.0:8080 \
  --target 192.168.1.50:8080 \
  --mac aa:bb:cc:dd:ee:ff \
  --broadcast 192.168.1.255
```

An example systemd unit for the proxy is provided in [smoothllm-wake-proxy.service](../packaging/systemd/smoothllm-wake-proxy.service).

## Hardware Qualification Notes

GPU suspend/resume (`S3` deep sleep vs `s2idle`) is hardware- and driver-dependent and must be qualified per tuple ([GPU-COMPATIBILITY](GPU-COMPATIBILITY.md)):
- **BIOS/UEFI:** enable *Wake on PCIe / Wake on LAN* and ensure ErP / deep power-down does not cut NIC standby power.
- **AMD (`amdgpu`):** stopping resident ROCm/KFD inference servers via `stop_services_before_sleep` before `systemctl suspend` (and restarting them on wake) avoids `amdgpu`/`amdkfd` S3 suspend wedges on multi-GPU RDNA3 (`gfx1100`). Verified end-to-end on dual RX 7900 XTX with `radiance.service`.
- **NVIDIA (`nvidia-open`):** enable `nvidia-suspend.service`, `nvidia-resume.service`, and `NVreg_PreserveVideoMemoryAllocations=1` when preserving VRAM allocations across suspend.
