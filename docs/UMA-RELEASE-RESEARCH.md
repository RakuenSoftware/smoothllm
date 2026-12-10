# Shared-memory accelerators and kernel release qualification

Status: vendor documentation review; AMD UMA (`gfx1151`) awaits physical hardware. NVIDIA Blackwell (`sm_120`) open modules and CUDA `13.5` are LXC- and VM-verified.

## AMD UMA (Ryzen AI Max `gfx1151`)

AMD documents `gfx1151` KFD fixes (`7f26af7` and `7445db6`, upstream since `6.18.4`) and recommends a small firmware VRAM carveout (such as `0.5 GB`) paired with flexible GTT allocations. `ttm.pages_limit` counts host pages, not bytes; always compute from the host page size.

Detect supported AMD SMI carveout interfaces at runtime rather than assuming VBIOS support. Changes require a reboot, must leave OS memory headroom, and must never double-count unified memory as RAM plus VRAM.

## NVIDIA kernel and runtime release policy

Blackwell (`sm_120`, RTX 5080) requires NVIDIA's open kernel modules (`nvidia-kernel-open-dkms`). Closed proprietary kernel modules (`nvidia-kernel-dkms`) are blocked at `-1` in `packaging/apt/91-smoothllm-nvidia-pins.pref`. Open modules still require matched proprietary userspace (`libcuda1`) and GSP firmware.

Separate driver branch pinning (`620`) from versioned CUDA toolkits (`cuda-toolkit-13-5`). Do not treat forward-compatibility packages as a substitute for a qualified host driver.

## Promotion gates

Every kernel, driver, firmware, and runtime tuple must pass signed DKMS build against packaged headers, Secure Boot load, device enumeration, UVM allocation pressure, sustained inference, OpenZFS and cross-flavor checks, and last-known-good rollback. Compilation or DKMS build success alone never promotes a tuple.

## References

- [AMD RDNA 3.5 system optimization](https://rocm.docs.amd.com/en/latest/reference/system-optimization/rdna3-5.html)
- [AMD SMI CLI documentation](https://rocm.docs.amd.com/projects/amdsmi/en/latest/how-to/amdsmi-cli-tool.html)
- [NVIDIA open kernel modules](https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/latest/kernel-modules.html)
- [NVIDIA CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/latest/forward-compatibility.html)
