"""Hardware-to-tuple recommendation without force-probing unsupported devices."""

from __future__ import annotations

from typing import Any

# Known PCI device IDs mapped to (vendor_id, gpu_arch, label, tuple_id, requires_proprietary_consent)
KNOWN_PCI_MATCHES: dict[tuple[str, str], dict[str, Any]] = {
    ("0x1002", "0x744c"): {
        "gpu_arch": "gfx1100",
        "label": "AMD Radeon RX 7900 XTX / XT (Navi 31)",
        "tuple_id": "smoothllm-0.1-gfx1100-candidate",
        "channel_packages": ["smoothllm-rocm-repo", "smoothllm-mesa-backports"],
        "runtime_packages": ["amdrocm10.2-gfx1100", "mesa-vulkan-drivers", "firmware-amd-graphics"],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x7448"): {
        "gpu_arch": "gfx1100",
        "label": "AMD Radeon PRO W7900 (Navi 31)",
        "tuple_id": "smoothllm-0.1-gfx1100-candidate",
        "channel_packages": ["smoothllm-rocm-repo", "smoothllm-mesa-backports"],
        "runtime_packages": ["amdrocm10.2-gfx1100", "mesa-vulkan-drivers", "firmware-amd-graphics"],
        "requires_proprietary_consent": False,
    },
    ("0x1002", "0x744a"): {
        "gpu_arch": "gfx1100",
        "label": "AMD Radeon PRO W7800 (Navi 31)",
        "tuple_id": "smoothllm-0.1-gfx1100-candidate",
        "channel_packages": ["smoothllm-rocm-repo", "smoothllm-mesa-backports"],
        "runtime_packages": ["amdrocm10.2-gfx1100", "mesa-vulkan-drivers", "firmware-amd-graphics"],
        "requires_proprietary_consent": False,
    },
    ("0x10de", "0x2c02"): {
        "gpu_arch": "sm_120",
        "label": "NVIDIA GeForce RTX 5080 (GB203, Blackwell)",
        "tuple_id": "smoothllm-0.3-rtx5080-cuda-candidate",
        "channel_packages": ["smoothllm-cuda-repo"],
        "runtime_packages": ["nvidia-kernel-open-dkms", "cuda-toolkit-13-5"],
        "requires_proprietary_consent": True,
    },
    ("0x8086", "0x56a0"): {
        "gpu_arch": "xe_anv",
        "label": "Intel Arc A770 (Alchemist)",
        "tuple_id": "smoothllm-0.4-intel-sycl-vulkan-candidate",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": ["mesa-vulkan-drivers", "firmware-intel-graphics"],
        "requires_proprietary_consent": False,
    },
    ("0x8086", "0xe20b"): {
        "gpu_arch": "xe_anv",
        "label": "Intel Arc B580 (Battlemage)",
        "tuple_id": "smoothllm-0.4-intel-sycl-vulkan-candidate",
        "channel_packages": ["smoothllm-mesa-backports"],
        "runtime_packages": ["mesa-vulkan-drivers", "firmware-intel-graphics"],
        "requires_proprietary_consent": False,
    },
}

FALLBACK_TUPLE_ID = "smoothllm-0.1-cpu-vulkan-candidate"


def recommend_tuples(report: dict[str, Any]) -> dict[str, Any]:
    """Recommend candidate SmoothLLM tuples and channel/runtime packages for detected GPUs."""
    devices = report.get("gpus", {}).get("drm_devices", [])
    matches: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    seen_tuples: set[str] = set()
    channel_pkgs: set[str] = set()
    runtime_pkgs: set[str] = set()

    for dev in devices:
        vendor_id = str(dev.get("vendor_id", "")).lower()
        device_id = str(dev.get("device_id", "")).lower()
        key = (vendor_id, device_id)
        if key in KNOWN_PCI_MATCHES:
            info = KNOWN_PCI_MATCHES[key]
            matches.append(
                {
                    "card": dev.get("card"),
                    "vendor_id": vendor_id,
                    "device_id": device_id,
                    "label": info["label"],
                    "gpu_arch": info["gpu_arch"],
                    "tuple_id": info["tuple_id"],
                    "requires_proprietary_consent": info["requires_proprietary_consent"],
                }
            )
            seen_tuples.add(info["tuple_id"])
            channel_pkgs.update(info["channel_packages"])
            runtime_pkgs.update(info["runtime_packages"])
        else:
            unmatched.append(
                {
                    "card": dev.get("card"),
                    "vendor": dev.get("vendor"),
                    "vendor_id": vendor_id,
                    "device_id": device_id,
                    "driver": dev.get("driver"),
                }
            )

    recommended_ids = sorted(seen_tuples)
    if not recommended_ids:
        recommended_ids = [FALLBACK_TUPLE_ID]
        channel_pkgs.add("smoothllm-mesa-backports")
        runtime_pkgs.update(["mesa-vulkan-drivers", "libvulkan1"])

    return {
        "recommended_tuples": recommended_ids,
        "fallback_tuple": FALLBACK_TUPLE_ID,
        "recommended_channel_packages": sorted(channel_pkgs),
        "recommended_runtime_packages": sorted(runtime_pkgs),
        "requires_proprietary_consent": any(
            m["requires_proprietary_consent"] for m in matches
        ),
        "matched_devices": matches,
        "unmatched_devices": unmatched,
    }
