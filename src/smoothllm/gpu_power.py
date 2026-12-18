"""Per-GPU wattage cap discovery, safe application, rollback, restore, and power sampling.

Supports:
  - AMD GPUs (`amdgpu`) via `/sys/bus/pci/devices/<bdf>/hwmon/hwmon*/power1_cap`
  - NVIDIA GPUs via `nvidia-smi -i <bdf> -pl <watts>`
  - Intel GPUs (`xe`/`i915`) via `/sys/bus/pci/devices/<bdf>/hwmon/hwmon*/power1_cap` (or `power1_max`)

Safety invariants:
  - Targets are resolved to canonical PCI BDF addresses (never assuming fixed DRM card order).
  - Never exceeds hardware/VBIOS `max_watts` or drops below `min_watts` (no overclocking).
  - Captures pre-change caps to state file before writing and verifies readback after writing.
  - On any multi-GPU write failure, rolls back already-modified GPUs to their saved caps.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import statistics
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from smoothllm.inventory import discover_inventory

DEFAULT_GPU_CAP_STATE_PATH = Path("/run/smoothllm/gpu-power-cap-state.json")
_PCI_BDF_RE = re.compile(r"^[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]$")
_MICROWATTS_PER_WATT = 1_000_000.0
_READBACK_TOLERANCE_W = 1.5


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _read_microwatts_as_watts(path: Path) -> float | None:
    raw = _read_text(path)
    if not raw or not raw.isdigit():
        return None
    return round(int(raw) / _MICROWATTS_PER_WATT, 2)


def _is_writable(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        mode = path.stat().st_mode
        # On sysfs, root-writable files typically have 0o644 or 0o664; check any write bit
        return bool(mode & 0o222)
    except OSError:
        return False


def _default_cmd_runner(args: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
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


def _normalize_bdf(raw: str) -> str:
    bdf = raw.strip().lower()
    # NVML may emit 8-digit PCI domain (e.g. 00000000:01:00.0)
    bdf = re.sub(r"^0000(?=[0-9a-f]{4}:)", "", bdf)
    return bdf


def _drm_card_by_bdf(root: Path) -> dict[str, str]:
    """Map canonical PCI BDF -> DRM card name (e.g. 'card0') where a DRM node exists."""
    mapping: dict[str, str] = {}
    drm_dir = root / "sys/class/drm"
    if not drm_dir.is_dir():
        return mapping
    for card in sorted(drm_dir.glob("card[0-9]*")):
        if "-" in card.name:
            continue
        dev_link = card / "device"
        if not dev_link.exists():
            continue
        try:
            resolved = dev_link.resolve().name.lower()
        except OSError:
            continue
        if _PCI_BDF_RE.fullmatch(resolved):
            mapping[resolved] = card.name
    return mapping


def _find_hwmon_dir(pci_dev_dir: Path) -> Path | None:
    hwmon_root = pci_dev_dir / "hwmon"
    if not hwmon_root.is_dir():
        return None
    for candidate in sorted(hwmon_root.glob("hwmon*")):
        if candidate.is_dir():
            return candidate
    return None


def _parse_float(raw: str) -> float | None:
    s = raw.strip()
    if not s or s.lower() in {"n/a", "[n/a]", "[not supported]", "not supported"}:
        return None
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def _probe_nvidia_power_caps(
    cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
) -> dict[str, dict[str, Any]]:
    """Query NVIDIA GPU power limits via nvidia-smi."""
    rc, out, _ = cmd_runner(
        [
            "nvidia-smi",
            "--query-gpu=pci.bus_id,name,power.draw,power.limit,power.default_limit,power.min_limit,power.max_limit",
            "--format=csv,noheader,nounits",
        ],
        5.0,
    )
    if rc != 0 or not out:
        return {}
    caps: dict[str, dict[str, Any]] = {}
    for row in csv.reader(out.splitlines()):
        if len(row) != 7:
            continue
        raw_bdf, name, draw, cur, default, min_w, max_w = (c.strip() for c in row)
        bdf = _normalize_bdf(raw_bdf)
        if not _PCI_BDF_RE.fullmatch(bdf):
            continue
        cur_w = _parse_float(cur)
        min_v = _parse_float(min_w)
        max_v = _parse_float(max_w)
        supported = cur_w is not None and min_v is not None and max_v is not None and max_v > 0
        caps[bdf] = {
            "model_name": name or None,
            "current_draw_w": _parse_float(draw),
            "current_cap_w": cur_w,
            "default_cap_w": _parse_float(default),
            "min_cap_w": min_v,
            "max_cap_w": max_v,
            "supported": supported,
            "control_method": "nvidia-smi" if supported else "unsupported",
            "control_path": None,
        }
    return caps


def probe_gpu_power_caps(
    root: Path = Path("/"),
    cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
) -> list[dict[str, Any]]:
    """Discover all GPUs and their wattage cap capabilities, limits, and live power draw."""
    inv = discover_inventory(root=root)
    card_by_bdf = _drm_card_by_bdf(root)
    has_nvidia = any(d.vendor == "nvidia" for d in inv.devices)
    nvidia_caps = (
        _probe_nvidia_power_caps(cmd_runner=cmd_runner)
        if has_nvidia and (root == Path("/") or cmd_runner is not _default_cmd_runner)
        else {}
    )

    results: list[dict[str, Any]] = []
    for dev in inv.devices:
        bdf = dev.device_id
        pci_dir = root / "sys/bus/pci/devices" / bdf
        card_name = card_by_bdf.get(bdf)
        entry: dict[str, Any] = {
            "device_id": bdf,
            "card": card_name,
            "vendor": dev.vendor,
            "pci_vendor_id": dev.pci_vendor_id,
            "pci_device_id": dev.pci_device_id,
            "arch": dev.arch,
            "model_name": None,
            "supported": False,
            "control_method": "unsupported",
            "control_path": None,
            "current_draw_w": None,
            "current_cap_w": None,
            "default_cap_w": None,
            "min_cap_w": None,
            "max_cap_w": None,
        }

        if dev.vendor == "nvidia":
            nv = nvidia_caps.get(bdf)
            if nv:
                entry.update(nv)
            results.append(entry)
            continue

        hwmon_dir = _find_hwmon_dir(pci_dir)
        if hwmon_dir is None and card_name:
            hwmon_dir = _find_hwmon_dir(root / "sys/class/drm" / card_name / "device")

        if hwmon_dir is not None:
            draw_w = _read_microwatts_as_watts(hwmon_dir / "power1_average")
            if draw_w is None:
                draw_w = _read_microwatts_as_watts(hwmon_dir / "power1_input")
            entry["current_draw_w"] = draw_w

            cap_file = hwmon_dir / "power1_cap"
            if not cap_file.is_file() and dev.vendor == "intel":
                alt_file = hwmon_dir / "power1_max"
                if alt_file.is_file():
                    cap_file = alt_file

            if cap_file.is_file():
                cur_cap = _read_microwatts_as_watts(cap_file)
                default_cap = _read_microwatts_as_watts(hwmon_dir / "power1_cap_default")
                if default_cap is None:
                    default_cap = _read_microwatts_as_watts(hwmon_dir / "power1_rated_max")
                min_cap = _read_microwatts_as_watts(hwmon_dir / "power1_cap_min")
                max_cap = _read_microwatts_as_watts(hwmon_dir / "power1_cap_max")
                if max_cap is None and dev.vendor == "intel":
                    max_cap = default_cap
                writable = _is_writable(cap_file)
                entry.update(
                    {
                        "supported": writable and cur_cap is not None,
                        "control_method": "hwmon_sysfs" if writable else "read_only",
                        "control_path": str(cap_file),
                        "current_cap_w": cur_cap,
                        "default_cap_w": default_cap,
                        "min_cap_w": min_cap if min_cap is not None else 0.0,
                        "max_cap_w": max_cap,
                    }
                )

        results.append(entry)

    return results


def parse_gpu_cap_specs(specs: list[str]) -> dict[str, float]:
    """Parse CLI/config cap specs like ['gfx1100=210', 'gfx906=170'] into {selector: watts}."""
    parsed: dict[str, float] = {}
    for raw in specs:
        for item in raw.split(","):
            token = item.strip()
            if not token:
                continue
            if "=" not in token:
                raise ValueError(
                    f"Invalid GPU power cap spec {token!r}; expected TARGET=WATTS (e.g. gfx1100=210 or 0000:03:00.0=210)"
                )
            selector, raw_w = token.split("=", 1)
            selector = selector.strip().lower()
            if not selector:
                raise ValueError(f"Empty GPU target selector in {token!r}")
            try:
                watts = float(raw_w.strip().rstrip("wW"))
            except ValueError as exc:
                raise ValueError(f"Invalid wattage value in {token!r}") from exc
            if watts <= 0:
                raise ValueError(f"GPU power cap must be > 0W, got {watts}W for {selector!r}")
            parsed[selector] = round(watts, 2)
    return parsed


def resolve_gpu_cap_targets(
    caps_by_selector: dict[str, float],
    devices: list[dict[str, Any]],
) -> dict[str, float]:
    """Resolve flexible selectors (PCI BDF, DRM card, arch like gfx1100/gfx906, or 'all') to PCI BDFs.

    Precedence: 'all' < arch selector < DRM card < explicit PCI BDF.
    """
    resolved: dict[str, float] = {}

    def _matching_devices(selector: str) -> list[dict[str, Any]]:
        sel = selector.strip().lower()
        if sel == "all":
            return [d for d in devices if d.get("supported")]
        if _PCI_BDF_RE.fullmatch(sel):
            return [d for d in devices if str(d.get("device_id", "")).lower() == sel]
        by_card = [d for d in devices if str(d.get("card") or "").lower() == sel]
        if by_card:
            return by_card
        by_arch = [d for d in devices if str(d.get("arch") or "").lower() == sel]
        if by_arch:
            return by_arch
        return []

    def _priority(sel: str) -> int:
        s = sel.strip().lower()
        if s == "all":
            return 0
        if _PCI_BDF_RE.fullmatch(s):
            return 3
        if s.startswith("card") and s[4:].isdigit():
            return 2
        return 1

    for selector, watts in sorted(caps_by_selector.items(), key=lambda kv: (_priority(kv[0]), kv[0])):
        matches = _matching_devices(selector)
        if not matches:
            raise ValueError(f"No GPU matched power-cap selector {selector!r}")
        for dev in matches:
            if not dev.get("supported"):
                raise ValueError(
                    f"GPU {dev['device_id']} ({dev.get('vendor')}/{dev.get('arch') or 'unknown'}) "
                    f"does not support programmable wattage caps (method={dev.get('control_method')})"
                )
            resolved[str(dev["device_id"])] = round(float(watts), 2)

    return resolved


def _validate_target_watts(dev: dict[str, Any], target_w: float) -> None:
    if target_w <= 0:
        raise ValueError(f"GPU {dev['device_id']}: target wattage must be > 0W (got {target_w}W)")
    min_w = dev.get("min_cap_w")
    max_w = dev.get("max_cap_w")
    if min_w is not None and target_w < float(min_w):
        raise ValueError(
            f"GPU {dev['device_id']}: requested {target_w}W is below hardware minimum {min_w}W"
        )
    if max_w is not None and target_w > float(max_w):
        raise ValueError(
            f"GPU {dev['device_id']}: requested {target_w}W exceeds hardware maximum {max_w}W "
            "(overclocking / exceeding VBIOS limit is disallowed)"
        )


def _write_single_gpu_cap(
    dev: dict[str, Any],
    target_w: float,
    cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
) -> float:
    """Write a single GPU power cap and verify readback; returns verified readback wattage."""
    method = dev.get("control_method")
    bdf = str(dev["device_id"])

    if method == "hwmon_sysfs":
        control_path = Path(str(dev["control_path"]))
        microwatts = int(round(target_w * _MICROWATTS_PER_WATT))
        control_path.write_text(f"{microwatts}\n", encoding="utf-8")
        readback = _read_microwatts_as_watts(control_path)
        if readback is None or abs(readback - target_w) > _READBACK_TOLERANCE_W:
            raise OSError(
                f"GPU {bdf} power1_cap readback mismatch: requested {target_w}W, read back {readback}W"
            )
        return readback

    if method == "nvidia-smi":
        # nvidia-smi accepts integer watts cleanly across all drivers
        watts_arg = str(int(round(target_w))) if abs(target_w - round(target_w)) < 1e-6 else f"{target_w:.1f}"
        rc, out, err = cmd_runner(["nvidia-smi", "-i", bdf, "-pl", watts_arg], 10.0)
        if rc != 0:
            raise OSError(f"nvidia-smi -i {bdf} -pl {watts_arg} failed: {err or out}")
        nv_after = _probe_nvidia_power_caps(cmd_runner=cmd_runner).get(bdf, {})
        readback = nv_after.get("current_cap_w")
        if readback is None or abs(float(readback) - target_w) > _READBACK_TOLERANCE_W:
            raise OSError(
                f"GPU {bdf} nvidia-smi readback mismatch: requested {target_w}W, read back {readback}W"
            )
        return float(readback)

    raise ValueError(f"GPU {bdf}: unsupported control method {method!r}")


def _load_saved_cap_state(state_path: Path | None) -> dict[str, dict[str, Any]]:
    if state_path is None or not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cap_state(state_path: Path, state: dict[str, dict[str, Any]]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def apply_gpu_power_caps(
    caps: dict[str, float],
    *,
    root: Path = Path("/"),
    state_path: Path | None = DEFAULT_GPU_CAP_STATE_PATH,
    dry_run: bool = False,
    cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
) -> dict[str, Any]:
    """Validate and apply per-GPU wattage caps with state capture, readback, and rollback."""
    if not caps:
        raise ValueError("At least one GPU power cap target must be specified")

    devices = probe_gpu_power_caps(root=root, cmd_runner=cmd_runner)
    dev_by_bdf = {str(d["device_id"]): d for d in devices}
    resolved = resolve_gpu_cap_targets(caps, devices)

    for bdf, target_w in resolved.items():
        _validate_target_watts(dev_by_bdf[bdf], target_w)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requested": dict(caps),
            "resolved_caps_w": resolved,
            "applied": [
                {
                    "device_id": bdf,
                    "card": dev_by_bdf[bdf].get("card"),
                    "arch": dev_by_bdf[bdf].get("arch"),
                    "previous_cap_w": dev_by_bdf[bdf].get("current_cap_w"),
                    "target_cap_w": target_w,
                    "control_method": dev_by_bdf[bdf].get("control_method"),
                }
                for bdf, target_w in sorted(resolved.items())
            ],
            "errors": {},
            "rolled_back": False,
        }

    # Preserve original caps in state_path without clobbering already-saved originals
    existing_state = _load_saved_cap_state(state_path)
    pre_call_caps: dict[str, float] = {}
    for bdf in resolved:
        cur = dev_by_bdf[bdf].get("current_cap_w")
        if cur is not None:
            pre_call_caps[bdf] = float(cur)
        if bdf not in existing_state and cur is not None:
            existing_state[bdf] = {
                "original_cap_w": float(cur),
                "default_cap_w": dev_by_bdf[bdf].get("default_cap_w"),
                "card": dev_by_bdf[bdf].get("card"),
                "arch": dev_by_bdf[bdf].get("arch"),
                "vendor": dev_by_bdf[bdf].get("vendor"),
            }
    if state_path is not None and existing_state:
        _save_cap_state(state_path, existing_state)

    applied: list[dict[str, Any]] = []
    applied_bdfs: list[str] = []
    errors: dict[str, str] = {}

    for bdf, target_w in sorted(resolved.items()):
        dev = dev_by_bdf[bdf]
        try:
            verified_w = _write_single_gpu_cap(dev, target_w, cmd_runner=cmd_runner)
            applied_bdfs.append(bdf)
            applied.append(
                {
                    "device_id": bdf,
                    "card": dev.get("card"),
                    "arch": dev.get("arch"),
                    "previous_cap_w": pre_call_caps.get(bdf),
                    "target_cap_w": target_w,
                    "verified_cap_w": verified_w,
                    "control_method": dev.get("control_method"),
                }
            )
        except (OSError, ValueError) as exc:
            errors[bdf] = str(exc)
            # Roll back already-modified GPUs so multi-GPU hosts never stay split-capped
            rollback_errors: dict[str, str] = {}
            for rb_bdf in applied_bdfs:
                prev_w = pre_call_caps.get(rb_bdf)
                if prev_w is not None:
                    try:
                        _write_single_gpu_cap(dev_by_bdf[rb_bdf], prev_w, cmd_runner=cmd_runner)
                    except (OSError, ValueError) as rb_exc:
                        rollback_errors[rb_bdf] = str(rb_exc)
            return {
                "ok": False,
                "dry_run": False,
                "requested": dict(caps),
                "resolved_caps_w": resolved,
                "applied": [],
                "errors": errors,
                "rolled_back": True,
                "rollback_errors": rollback_errors,
            }

    return {
        "ok": True,
        "dry_run": False,
        "requested": dict(caps),
        "resolved_caps_w": resolved,
        "applied": applied,
        "errors": {},
        "rolled_back": False,
    }


def restore_gpu_power_caps(
    *,
    targets: list[str] | None = None,
    use_hardware_default: bool = False,
    root: Path = Path("/"),
    state_path: Path | None = DEFAULT_GPU_CAP_STATE_PATH,
    dry_run: bool = False,
    cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
) -> dict[str, Any]:
    """Restore GPU power caps from saved state file or hardware/VBIOS defaults."""
    devices = probe_gpu_power_caps(root=root, cmd_runner=cmd_runner)
    dev_by_bdf = {str(d["device_id"]): d for d in devices}
    saved = _load_saved_cap_state(state_path)

    if targets:
        # Resolve target selectors using dummy positive wattage
        resolved_bdfs = sorted(
            resolve_gpu_cap_targets({t: 1.0 for t in targets}, devices).keys()
        )
    elif use_hardware_default:
        resolved_bdfs = [str(d["device_id"]) for d in devices if d.get("supported")]
    elif saved:
        resolved_bdfs = [bdf for bdf in sorted(saved.keys()) if bdf in dev_by_bdf and dev_by_bdf[bdf].get("supported")]
    else:
        resolved_bdfs = [
            str(d["device_id"])
            for d in devices
            if d.get("supported") and d.get("default_cap_w") is not None
        ]

    restored: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for bdf in resolved_bdfs:
        dev = dev_by_bdf[bdf]
        saved_entry = saved.get(bdf, {})
        if use_hardware_default:
            target_w = dev.get("default_cap_w") or saved_entry.get("default_cap_w") or saved_entry.get("original_cap_w")
        else:
            target_w = saved_entry.get("original_cap_w") or dev.get("default_cap_w")
        if target_w is None:
            errors[bdf] = "no saved original cap or hardware default_cap_w available"
            continue
        target_f = round(float(target_w), 2)
        if dry_run:
            restored.append(
                {
                    "device_id": bdf,
                    "card": dev.get("card"),
                    "arch": dev.get("arch"),
                    "target_cap_w": target_f,
                }
            )
            continue
        try:
            verified_w = _write_single_gpu_cap(dev, target_f, cmd_runner=cmd_runner)
            restored.append(
                {
                    "device_id": bdf,
                    "card": dev.get("card"),
                    "arch": dev.get("arch"),
                    "target_cap_w": target_f,
                    "verified_cap_w": verified_w,
                }
            )
            saved.pop(bdf, None)
        except (OSError, ValueError) as exc:
            errors[bdf] = str(exc)

    if not dry_run and not errors and state_path is not None:
        if saved:
            _save_cap_state(state_path, saved)
        else:
            try:
                state_path.unlink(missing_ok=True)
            except OSError:
                pass

    return {
        "ok": len(errors) == 0,
        "dry_run": dry_run,
        "restored": restored,
        "errors": errors,
    }


def sample_gpu_power_snapshot(
    root: Path = Path("/"),
    cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
) -> dict[str, Any]:
    """Take a single lightweight snapshot of per-GPU power draw (W) and temperature (°C)."""
    per_gpu_w: dict[str, float] = {}
    per_gpu_temp_c: dict[str, float] = {}

    pci_dir = root / "sys/bus/pci/devices"
    if pci_dir.is_dir():
        for dev in sorted(pci_dir.glob("*")):
            bdf = dev.name.lower()
            if not _PCI_BDF_RE.fullmatch(bdf):
                continue
            vendor = (_read_text(dev / "vendor") or "").lower()
            if vendor not in {"0x1002", "0x8086"}:
                continue
            hwmon = _find_hwmon_dir(dev)
            if hwmon is None:
                continue
            draw = _read_microwatts_as_watts(hwmon / "power1_average")
            if draw is None:
                draw = _read_microwatts_as_watts(hwmon / "power1_input")
            if draw is not None:
                per_gpu_w[bdf] = draw
            # Pick highest temperature sensor on this GPU (edge/junction/mem)
            temps: list[float] = []
            for tfile in sorted(hwmon.glob("temp*_input")):
                raw = _read_text(tfile)
                if raw and raw.lstrip("-").isdigit():
                    temps.append(round(int(raw) / 1000.0, 1))
            if temps:
                per_gpu_temp_c[bdf] = max(temps)

    # Also sample NVIDIA if nvidia-smi is available on live root or custom runner
    if root == Path("/") or cmd_runner is not _default_cmd_runner:
        rc, out, _ = cmd_runner(
            [
                "nvidia-smi",
                "--query-gpu=pci.bus_id,power.draw,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            3.0,
        )
        if rc == 0 and out:
            for row in csv.reader(out.splitlines()):
                if len(row) != 3:
                    continue
                bdf = _normalize_bdf(row[0])
                if not _PCI_BDF_RE.fullmatch(bdf):
                    continue
                draw = _parse_float(row[1])
                temp = _parse_float(row[2])
                if draw is not None:
                    per_gpu_w[bdf] = draw
                if temp is not None:
                    per_gpu_temp_c[bdf] = temp

    total_w = round(sum(per_gpu_w.values()), 2) if per_gpu_w else None
    return {
        "timestamp_s": time.monotonic(),
        "total_power_w": total_w,
        "per_gpu_power_w": per_gpu_w,
        "per_gpu_max_temp_c": per_gpu_temp_c,
    }


@dataclass
class GpuPowerSampler:
    """Background sampler collecting GPU power draw (W) and max temperatures during a benchmark."""

    interval_s: float = 0.5
    root: Path = Path("/")
    cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner

    def __post_init__(self) -> None:
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._samples: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            snap = sample_gpu_power_snapshot(root=self.root, cmd_runner=self.cmd_runner)
            with self._lock:
                self._samples.append(snap)
            self._stop_event.wait(self.interval_s)

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=max(2.0, self.interval_s * 2))
            self._thread = None
        # Ensure at least one sample even for very fast runs
        with self._lock:
            if not self._samples:
                self._samples.append(sample_gpu_power_snapshot(root=self.root, cmd_runner=self.cmd_runner))
            samples = list(self._samples)
        return summarize_gpu_power_samples(samples)


def summarize_gpu_power_samples(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate total and per-GPU wattage and temperature statistics."""
    totals = [float(s["total_power_w"]) for s in samples if s.get("total_power_w") is not None]
    per_gpu_series: dict[str, list[float]] = {}
    per_gpu_temp_series: dict[str, list[float]] = {}

    for snap in samples:
        for bdf, w in (snap.get("per_gpu_power_w") or {}).items():
            per_gpu_series.setdefault(bdf, []).append(float(w))
        for bdf, t in (snap.get("per_gpu_max_temp_c") or {}).items():
            per_gpu_temp_series.setdefault(bdf, []).append(float(t))

    def _stats(vals: list[float]) -> dict[str, float]:
        return {
            "min": round(min(vals), 2),
            "mean": round(statistics.mean(vals), 2),
            "max": round(max(vals), 2),
        }

    return {
        "sample_count": len(samples),
        "total_power_w": _stats(totals) if totals else None,
        "per_gpu_power_w": {bdf: _stats(vals) for bdf, vals in sorted(per_gpu_series.items())},
        "per_gpu_max_temp_c": {bdf: _stats(vals) for bdf, vals in sorted(per_gpu_temp_series.items())},
    }
