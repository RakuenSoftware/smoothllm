"""Read-only hardware, kernel, driver, runtime, and guardrail probes."""

from __future__ import annotations

import datetime as _dt
import glob
import gzip
import os
import platform
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

RELEVANT_ISA_FLAGS = (
    "sse4_2",
    "avx",
    "avx2",
    "fma",
    "f16c",
    "avx512f",
    "avx512_vnni",
    "avx512_bf16",
    "amx_tile",
    "amx_bf16",
    "amx_int8",
)

PCI_VENDOR_NAMES = {
    "0x1002": "AMD",
    "0x10de": "NVIDIA",
    "0x8086": "Intel",
}


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _run_cmd(args: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    if not shutil.which(args[0]):
        return 127, "", f"{args[0]} not found"
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def parse_os_release(content: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip().strip('"').strip("'")
        data[key.strip()] = val
    return data


def probe_os(root: Path = Path("/")) -> dict[str, Any]:
    os_release_text = _read_text(root / "etc/os-release") or ""
    parsed = parse_os_release(os_release_text)
    return {
        "id": parsed.get("ID", "unknown"),
        "version_id": parsed.get("VERSION_ID", ""),
        "version_codename": parsed.get("VERSION_CODENAME", ""),
        "pretty_name": parsed.get("PRETTY_NAME", platform.platform()),
        "architecture": platform.machine(),
    }


def _read_kernel_config(release: str, root: Path = Path("/")) -> dict[str, str]:
    keys_of_interest = {
        "CONFIG_SCHED_BORE",
        "CONFIG_HZ",
        "CONFIG_HZ_250",
        "CONFIG_HZ_1000",
        "CONFIG_PREEMPT",
        "CONFIG_PREEMPT_VOLUNTARY",
        "CONFIG_PREEMPT_LAZY",
        "CONFIG_DEBUG_INFO_BTF",
        "CONFIG_SCHED_CLASS_EXT",
        "CONFIG_DRM_AMDGPU",
        "CONFIG_HSA_AMD",
    }
    raw: str | None = None
    boot_cfg = root / "boot" / f"config-{release}"
    proc_cfg = root / "proc/config.gz"
    if boot_cfg.is_file():
        raw = _read_text(boot_cfg)
    elif proc_cfg.is_file():
        try:
            with gzip.open(proc_cfg, "rt", encoding="utf-8", errors="replace") as fh:
                raw = fh.read()
        except OSError:
            raw = None

    found: dict[str, str] = {}
    if not raw:
        return found
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("# ") and line.endswith(" is not set"):
            sym = line[2 : -len(" is not set")].strip()
            if sym in keys_of_interest:
                found[sym] = "n"
        elif "=" in line and not line.startswith("#"):
            sym, val = line.split("=", 1)
            if sym in keys_of_interest:
                found[sym] = val
    return found


def probe_kernel(root: Path = Path("/")) -> dict[str, Any]:
    uname = platform.uname()
    release = uname.release
    cmdline = _read_text(root / "proc/cmdline") or ""
    bore_sysctl = _read_text(root / "proc/sys/kernel/sched_bore")

    modules: list[str] = []
    modules_text = _read_text(root / "proc/modules") or ""
    for line in modules_text.splitlines():
        parts = line.split()
        if parts:
            modules.append(parts[0])

    config = _read_kernel_config(release, root=root)
    is_smoothkernel = "smoothkernel" in release
    is_experimental = "-exp-" in release
    is_rc = bool(re.search(r"-rc\d+", release))

    return {
        "release": release,
        "version": uname.version,
        "cmdline": cmdline,
        "is_smoothkernel": is_smoothkernel,
        "is_experimental_variant": is_experimental,
        "is_rc_kernel": is_rc,
        "sched_bore_sysctl": bore_sysctl,
        "config": config,
        "loaded_compute_modules": sorted(
            m
            for m in modules
            if m in {"amdgpu", "amdkfd", "nvidia", "nvidia_uvm", "nvidia_drm", "i915", "xe", "zfs"}
        ),
    }


def parse_cpuinfo(content: str) -> dict[str, Any]:
    model_name = "unknown"
    logical_cpus = 0
    physical_cores: set[tuple[str, str]] = set()
    flags: set[str] = set()
    current_phys_id = "0"
    current_core_id: str | None = None

    for line in content.splitlines():
        if not line.strip():
            if current_core_id is not None:
                physical_cores.add((current_phys_id, current_core_id))
            current_phys_id = "0"
            current_core_id = None
            continue
        if ":" not in line:
            continue
        key, val = [p.strip() for p in line.split(":", 1)]
        if key == "processor":
            logical_cpus += 1
        elif key == "model name" and model_name == "unknown":
            model_name = val
        elif key == "physical id":
            current_phys_id = val
        elif key == "core id":
            current_core_id = val
        elif key == "flags" and not flags:
            flags = set(val.split())

    if current_core_id is not None:
        physical_cores.add((current_phys_id, current_core_id))

    if {"avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl"}.issubset(flags):
        hwcaps = "x86-64-v4"
    elif {"avx2", "fma", "f16c"}.issubset(flags):
        hwcaps = "x86-64-v3"
    elif "sse4_2" in flags:
        hwcaps = "x86-64-v2"
    else:
        hwcaps = "x86-64-v1"

    return {
        "model_name": model_name,
        "logical_cpus": logical_cpus,
        "physical_cores": len(physical_cores) if physical_cores else logical_cpus,
        "isa_flags": [f for f in RELEVANT_ISA_FLAGS if f in flags],
        "x86_64_hwcaps_level": hwcaps,
    }


def probe_cpu(root: Path = Path("/")) -> dict[str, Any]:
    cpuinfo = _read_text(root / "proc/cpuinfo") or ""
    info = parse_cpuinfo(cpuinfo)
    cpufreq = root / "sys/devices/system/cpu/cpu0/cpufreq"
    governor = _read_text(cpufreq / "scaling_governor")
    scaling_driver = _read_text(cpufreq / "scaling_driver")
    epp = _read_text(cpufreq / "energy_performance_preference")
    smt_active = _read_text(root / "sys/devices/system/cpu/smt/active")
    info["scaling_governor"] = governor or "unknown"
    info["scaling_driver"] = scaling_driver or "unknown"
    info["energy_performance_preference"] = epp or "unknown"
    info["smt_active"] = smt_active == "1" if smt_active is not None else None
    info["resctrl_available"] = (root / "sys/fs/resctrl/info").is_dir()
    pmu_branches = (root / "sys/bus/event_source/devices/cpu/caps/branches").is_file()
    raw_flags = set()
    for line in cpuinfo.splitlines():
        if line.startswith("flags") and ":" in line:
            raw_flags = set(line.split(":", 1)[1].split())
            break
    info["branch_sampling_capable"] = bool(
        pmu_branches or ("amd_lbr_v2" in raw_flags) or ("brs" in raw_flags)
    )
    return info


def parse_meminfo(content: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for line in content.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if not parts:
            continue
        try:
            num = int(parts[0])
        except ValueError:
            continue
        unit = parts[1].lower() if len(parts) > 1 else ""
        if unit == "kb":
            values[key.strip()] = num * 1024
        else:
            values[key.strip()] = num
    return values


def _parse_bracketed_option(raw: str | None) -> str | None:
    if not raw:
        return None
    for tok in raw.split():
        if tok.startswith("[") and tok.endswith("]"):
            return tok[1:-1]
    return raw


def _parse_psi_file(raw: str | None) -> dict[str, float] | None:
    if not raw:
        return None
    result: dict[str, float] = {}
    for line in raw.splitlines():
        parts = line.split()
        if not parts:
            continue
        kind = parts[0]
        for token in parts[1:]:
            if token.startswith("avg10="):
                try:
                    result[f"{kind}_avg10"] = float(token.split("=", 1)[1])
                except ValueError:
                    pass
    return result or None


def probe_memory(root: Path = Path("/")) -> dict[str, Any]:
    meminfo = parse_meminfo(_read_text(root / "proc/meminfo") or "")
    page_size = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    numa_nodes: list[dict[str, Any]] = []
    node_dir = root / "sys/devices/system/node"
    if node_dir.is_dir():
        for entry in sorted(node_dir.glob("node[0-9]*")):
            cpulist = _read_text(entry / "cpulist") or ""
            dist_raw = _read_text(entry / "distance") or ""
            distances = [int(x) for x in dist_raw.split() if x.isdigit()]
            numa_nodes.append(
                {
                    "node": entry.name,
                    "cpulist": cpulist,
                    "distances": distances,
                }
            )

    ttm_pages_raw = _read_text(root / "sys/module/ttm/parameters/pages_limit")
    ttm_pages = int(ttm_pages_raw) if ttm_pages_raw and ttm_pages_raw.isdigit() else None
    ttm_limit_bytes = ttm_pages * page_size if ttm_pages is not None else None

    psi: dict[str, Any] = {}
    for res_name in ("cpu", "memory", "io"):
        parsed = _parse_psi_file(_read_text(root / "proc/pressure" / res_name))
        if parsed:
            psi[res_name] = parsed

    return {
        "total_bytes": meminfo.get("MemTotal", 0),
        "available_bytes": meminfo.get("MemAvailable", 0),
        "swap_total_bytes": meminfo.get("SwapTotal", 0),
        "hugepages_total": meminfo.get("HugePages_Total", 0),
        "page_size_bytes": page_size,
        "thp_enabled": _parse_bracketed_option(
            _read_text(root / "sys/kernel/mm/transparent_hugepage/enabled")
        ),
        "thp_defrag": _parse_bracketed_option(
            _read_text(root / "sys/kernel/mm/transparent_hugepage/defrag")
        ),
        "numa_balancing": _read_text(root / "proc/sys/kernel/numa_balancing"),
        "mglru_enabled": _read_text(root / "sys/kernel/mm/lru_gen/enabled"),
        "zswap_enabled": _read_text(root / "sys/module/zswap/parameters/enabled"),
        "numa_demotion_enabled": _read_text(root / "sys/kernel/mm/numa/demotion_enabled"),
        "ttm_pages_limit": ttm_pages,
        "ttm_limit_bytes": ttm_limit_bytes,
        "psi": psi,
        "numa_node_count": len(numa_nodes),
        "numa_nodes": numa_nodes,
    }


def _describe_device_node(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"path": str(path), "exists": False}
    try:
        st = path.stat()
        return {
            "path": str(path),
            "exists": True,
            "mode": oct(stat.S_IMODE(st.st_mode)),
            "uid": st.st_uid,
            "gid": st.st_gid,
        }
    except OSError as exc:
        return {"path": str(path), "exists": False, "error": str(exc)}


def probe_gpus(root: Path = Path("/")) -> dict[str, Any]:
    drm_dir = root / "sys/class/drm"
    devices: list[dict[str, Any]] = []
    if drm_dir.is_dir():
        for card in sorted(drm_dir.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev_dir = card / "device"
            if not dev_dir.exists():
                continue
            vendor_id = _read_text(dev_dir / "vendor") or "unknown"
            device_id = _read_text(dev_dir / "device") or "unknown"
            driver_link = dev_dir / "driver"
            driver_name = driver_link.resolve().name if driver_link.exists() else "unknown"
            pcie_speed = _read_text(dev_dir / "current_link_speed")
            pcie_width = _read_text(dev_dir / "current_link_width")
            vram_total = _read_text(dev_dir / "mem_info_vram_total")
            vram_used = _read_text(dev_dir / "mem_info_vram_used")
            vis_vram_total = _read_text(dev_dir / "mem_info_vis_vram_total")
            vbios_version = _read_text(dev_dir / "vbios_version")
            numa_node = _read_text(dev_dir / "numa_node")
            gpu: dict[str, Any] = {
                "card": card.name,
                "vendor_id": vendor_id,
                "vendor": PCI_VENDOR_NAMES.get(vendor_id.lower(), vendor_id),
                "device_id": device_id,
                "driver": driver_name,
                "pcie_link_speed": pcie_speed,
                "pcie_link_width": pcie_width,
                "numa_node": int(numa_node) if numa_node and numa_node.lstrip("-").isdigit() else None,
            }
            if vram_total and vram_total.isdigit():
                gpu["vram_total_bytes"] = int(vram_total)
            if vram_used and vram_used.isdigit():
                gpu["vram_used_bytes"] = int(vram_used)
            if vis_vram_total and vis_vram_total.isdigit():
                gpu["vis_vram_total_bytes"] = int(vis_vram_total)
                if "vram_total_bytes" in gpu and gpu["vram_total_bytes"] > 0:
                    gpu["rebar_enabled"] = (
                        gpu["vis_vram_total_bytes"] >= gpu["vram_total_bytes"] * 0.9
                    )
            if vbios_version:
                gpu["vbios_version"] = vbios_version
            devices.append(gpu)

    render_nodes = [
        _describe_device_node(Path(p))
        for p in sorted(glob.glob(str(root / "dev/dri/renderD*")))
    ]
    accel_nodes = [
        _describe_device_node(Path(p))
        for p in sorted(glob.glob(str(root / "dev/accel/accel*")))
    ]
    kfd_node = _describe_device_node(root / "dev/kfd")
    nvidiactl_node = _describe_device_node(root / "dev/nvidiactl")

    return {
        "drm_devices": devices,
        "kfd": kfd_node,
        "nvidiactl": nvidiactl_node,
        "render_nodes": render_nodes,
        "accel_nodes": accel_nodes,
    }


def probe_dpkg_packages(package_names: list[str] | None = None) -> dict[str, str]:
    """Return {package_name: version} for installed Debian packages."""
    cmd = ["dpkg-query", "-W", "-f=${Package}\t${Status}\t${Version}\n"]
    if package_names:
        cmd.extend(package_names)
    rc, out, _ = _run_cmd(cmd, timeout=5.0)
    if rc not in (0, 1) or not out:
        return {}
    installed: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and "install ok installed" in parts[1]:
            installed[parts[0]] = parts[2]
    return installed


def probe_runtimes(root: Path = Path("/")) -> dict[str, Any]:
    rocm_prefixes: list[str] = []
    opt_therock = root / "opt/smoothllm/therock"
    if opt_therock.exists():
        rocm_prefixes.append(str(opt_therock))
    opt_smoothllm = root / "opt/smoothllm"
    if opt_smoothllm.exists():
        for sub in sorted(opt_smoothllm.glob("therock-*")):
            if str(sub) not in rocm_prefixes:
                rocm_prefixes.append(str(sub))
    opt_rocm = root / "opt/rocm"
    if opt_rocm.exists():
        rocm_prefixes.append(str(opt_rocm))
        for sub in sorted(opt_rocm.glob("core-*")):
            rocm_prefixes.append(str(sub))

    tuned_rc, tuned_out, _ = _run_cmd(["tuned-adm", "active"])
    tuned_profile = tuned_out if tuned_rc == 0 else None

    vulkan_rc, vulkan_out, _ = _run_cmd(["vulkaninfo", "--summary"])
    vulkan_devices: list[str] = []
    if vulkan_rc == 0:
        for line in vulkan_out.splitlines():
            if "deviceName" in line:
                vulkan_devices.append(line.split("=", 1)[-1].strip())

    packages = probe_dpkg_packages()
    tracked_prefixes = (
        "linux-image-",
        "linux-headers-",
        "smoothllm-rocm-therock",
        "amdrocm",
        "mesa-vulkan-drivers",
        "libvulkan1",
        "firmware-amd-graphics",
        "firmware-intel-graphics",
        "amdgpu-dkms",
        "libamdhip64",
        "cuda-toolkit-",
        "cuda",
        "nvidia-kernel-open-dkms",
        "nvidia-kernel-dkms",
    )
    tracked_packages = {
        pkg: ver
        for pkg, ver in sorted(packages.items())
        if pkg.startswith(tracked_prefixes)
    }

    return {
        "rocm_prefixes": rocm_prefixes,
        "vulkan_devices": vulkan_devices,
        "tuned_active": tuned_profile,
        "tracked_packages": tracked_packages,
    }


FORBIDDEN_CMDLINE_FLAGS = (
    "mitigations=off",
    "iommu=off",
    "amd_iommu=off",
    "intel_iommu=off",
    "nowatchdog",
)


def probe_guardrails(
    env: dict[str, str] | None = None,
    root: Path = Path("/"),
) -> dict[str, Any]:
    active_env = os.environ if env is None else env
    global_env_vars = {
        k: active_env[k]
        for k in ("LD_PRELOAD", "LD_LIBRARY_PATH", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")
        if active_env.get(k)
    }
    ld_so_preload = _read_text(root / "etc/ld.so.preload")
    cmdline_tokens = set((_read_text(root / "proc/cmdline") or "").split())
    unsafe_cmdline = [flag for flag in FORBIDDEN_CMDLINE_FLAGS if flag in cmdline_tokens]
    busy_poll_raw = _read_text(root / "proc/sys/net/core/busy_poll")
    busy_read_raw = _read_text(root / "proc/sys/net/core/busy_read")
    global_busy_poll = (
        (busy_poll_raw is not None and busy_poll_raw.isdigit() and int(busy_poll_raw) > 0)
        or (busy_read_raw is not None and busy_read_raw.isdigit() and int(busy_read_raw) > 0)
    )
    meminfo = parse_meminfo(_read_text(root / "proc/meminfo") or "")
    static_hugepages_reserved = meminfo.get("HugePages_Total", 0) > 0
    return {
        "env_overrides": global_env_vars,
        "etc_ld_so_preload": ld_so_preload if ld_so_preload else None,
        "unsafe_kernel_cmdline": unsafe_cmdline,
        "global_busy_poll_enabled": global_busy_poll,
        "static_hugepages_reserved": static_hugepages_reserved,
    }


def probe_load(root: Path = Path("/")) -> dict[str, Any]:
    loadavg = _read_text(root / "proc/loadavg") or ""
    parts = loadavg.split()
    load_1m = float(parts[0]) if len(parts) >= 1 else None
    load_5m = float(parts[1]) if len(parts) >= 2 else None
    load_15m = float(parts[2]) if len(parts) >= 3 else None
    return {
        "load_1m": load_1m,
        "load_5m": load_5m,
        "load_15m": load_15m,
    }


_PCI_BDF_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]$")


def _hwmon_pci_address(dev: Path) -> str | None:
    """Resolve the PCI BDF address backing a /sys/class/hwmon/hwmon* device, if any."""
    dev_link = dev / "device"
    if not dev_link.exists():
        return None
    try:
        resolved = dev_link.resolve()
    except OSError:
        return None
    if _PCI_BDF_RE.match(resolved.name):
        return resolved.name
    return None


def probe_sensors(root: Path = Path("/")) -> list[dict[str, Any]]:
    """Read CPU/GPU temperature (°C) and power (W) telemetry from /sys/class/hwmon."""
    hwmon_dir = root / "sys/class/hwmon"
    if not hwmon_dir.is_dir():
        return []
    sensors: list[dict[str, Any]] = []
    for dev in sorted(hwmon_dir.glob("hwmon*")):
        name = _read_text(dev / "name")
        if not name:
            continue
        pci_address = _hwmon_pci_address(dev)
        temps: dict[str, float] = {}
        for tfile in sorted(dev.glob("temp*_input")):
            raw = _read_text(tfile)
            if not raw or not raw.lstrip("-").isdigit():
                continue
            prefix = tfile.name[: -len("_input")]
            label = _read_text(dev / f"{prefix}_label") or prefix
            temps[label] = round(int(raw) / 1000.0, 1)

        powers: dict[str, float] = {}
        for pattern in ("power*_average", "power*_input"):
            for pfile in sorted(dev.glob(pattern)):
                raw = _read_text(pfile)
                if not raw or not raw.isdigit():
                    continue
                prefix = pfile.name.split("_", 1)[0]
                label = _read_text(dev / f"{prefix}_label") or prefix
                if label not in powers:
                    powers[label] = round(int(raw) / 1_000_000.0, 2)

        if temps or powers:
            entry: dict[str, Any] = {
                "device": dev.name,
                "name": name,
                "temps_c": temps,
                "power_w": powers,
            }
            if pci_address:
                entry["pci_address"] = pci_address
            sensors.append(entry)
    return sensors


def collect_sleep_eligibility_report(root: Path = Path("/")) -> dict[str, Any]:
    """Collect only the fields needed by evaluate_sleep_eligibility (no vulkaninfo/tuned-adm/dpkg)."""
    return {
        "schema_version": 1,
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "cpu": probe_cpu(root=root),
        "gpus": probe_gpus(root=root),
        "load": probe_load(root=root),
    }


def collect_system_report(root: Path = Path("/")) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "os": probe_os(root=root),
        "kernel": probe_kernel(root=root),
        "cpu": probe_cpu(root=root),
        "memory": probe_memory(root=root),
        "gpus": probe_gpus(root=root),
        "runtimes": probe_runtimes(root=root),
        "guardrails": probe_guardrails(root=root),
        "load": probe_load(root=root),
        "sensors": probe_sensors(root=root),
    }


def check_host_idle(
    report: dict[str, Any],
    max_load_per_core: float = 0.25,
    max_vram_used_ratio: float = 0.05,
) -> tuple[bool, list[str]]:
    """Evaluate whether a host appears idle enough for controlled benchmarks."""
    reasons: list[str] = []
    load_1m = report.get("load", {}).get("load_1m")
    logical_cpus = max(1, report.get("cpu", {}).get("logical_cpus", 1))
    if load_1m is not None and (load_1m / logical_cpus) > max_load_per_core:
        reasons.append(
            f"1-minute load average {load_1m:.2f} exceeds idle threshold "
            f"{max_load_per_core * logical_cpus:.2f} ({max_load_per_core:.2f}/CPU)"
        )

    for gpu in report.get("gpus", {}).get("drm_devices", []):
        total = gpu.get("vram_total_bytes")
        used = gpu.get("vram_used_bytes")
        if total and used is not None and total > 0:
            ratio = used / total
            if ratio > max_vram_used_ratio:
                reasons.append(
                    f"{gpu.get('card', 'gpu')} VRAM usage is {ratio * 100:.1f}% "
                    f"(exceeds {max_vram_used_ratio * 100:.1f}% idle threshold)"
                )

    return len(reasons) == 0, reasons
