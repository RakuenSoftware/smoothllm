"""First-class Smoothinfer core runtime integration for SmoothLLM.

Owns SmoothLLM's native integration with RakuenSoftware/Smoothinfer:
- Binary & dynamic plugin discovery (libsi_{hip,cuda,vulkan,xdna,xpu,intel_npu}.so + XDNA AIE2 kernels)
- Live heterogeneous topology probing (`smoothinfer --devices --no-probe --json` & `/v1/devices`)
- Live server introspection (`/health`, `/v1/models`, 3-slot `/v1/native/banks`, `/metrics`)
- Canonical launch argv & unit-scoped environment planning shared by `smoothinfer.service`
  and managed `smoothllm-deploy@<id>.service` instances
- Atomic `/etc/smoothllm/smoothinfer.json` + `/etc/default/smoothinfer` configuration persistence
  and ordered systemd control (`aimee-native-smoothinfer.service` always stopped before `smoothinfer.service`)
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from smoothllm.aimee import (
    DEFAULT_AIMEE_NATIVE_BIN,
    AimeeNativePolicy,
    build_aimee_native_bridge_spec,
    default_aimee_native_port,
    match_aimee_native_model,
)
from smoothllm.ram_banks import DEFAULT_RAM_BANKS, resolve_ram_bank_env

DEFAULT_SMOOTHINFER_BIN = Path("/usr/bin/smoothinfer")
DEFAULT_SMOOTHINFER_BACKENDS_DIR = Path("/usr/lib/smoothllm/smoothinfer/backends")
DEFAULT_SMOOTHINFER_CONFIG_PATH = Path("/etc/smoothllm/smoothinfer.json")
DEFAULT_SMOOTHINFER_ENV_PATH = Path("/etc/default/smoothinfer")
DEFAULT_AIMEE_NATIVE_SMOOTHINFER_ENV_PATH = Path("/etc/default/aimee-native-smoothinfer")
DEFAULT_SMOOTHINFER_RUN_DIR = Path("/run/smoothllm")
DEFAULT_SMOOTHINFER_SOCKET = DEFAULT_SMOOTHINFER_RUN_DIR / "smoothinfer.sock"
DEFAULT_SMOOTHINFER_PORT = 8000
DEFAULT_AIMEE_NATIVE_SMOOTHINFER_PORT = 8001
SMOOTHINFER_SERVICE_UNIT = "smoothinfer.service"
AIMEE_NATIVE_SMOOTHINFER_UNIT = "aimee-native-smoothinfer.service"

VALID_SMOOTHINFER_KV_DTYPES = ("f32", "f16", "i8", "i6r", "i4r", "nvfp4")
VALID_SERVICE_ACTIONS = ("start", "stop", "restart", "enable", "disable")
SUPPORTED_SMOOTHINFER_FORMATS = (
    "gguf",
    "safetensors",
    "rad",
    "basalt",
    "strata",
    "onnx",
    "pytorch",
)

_KV_DTYPE_ALIASES: dict[str, str] = {
    "fp32": "f32",
    "fp16": "f16",
    "bf16": "f16",
    "q8_0": "i8",
    "fp8": "i8",
    "q4_0": "i4r",
}

PLUGIN_TO_BACKEND: tuple[tuple[str, str, str], ...] = (
    ("libsi_hip.so", "hip", "smoothllm-backend-smoothinfer-hip"),
    ("libsi_cuda.so", "cuda", "smoothllm-backend-smoothinfer-cuda"),
    ("libsi_vulkan.so", "vulkan", "smoothllm-backend-smoothinfer-vulkan"),
    ("libsi_xdna.so", "xdna", "smoothllm-backend-smoothinfer-xdna"),
    ("libsi_xpu.so", "xpu", "smoothllm-backend-smoothinfer-xpu"),
    ("libsi_intel_npu.so", "intel_npu", "smoothllm-backend-smoothinfer-intel-npu"),
)


def normalize_smoothinfer_kv_dtype(kv_dtype: str) -> str | None:
    """Normalize SmoothLLM KV dtype names to Smoothinfer --kv-dtype values."""
    low = kv_dtype.strip().lower()
    if low in VALID_SMOOTHINFER_KV_DTYPES:
        return low
    return _KV_DTYPE_ALIASES.get(low)


def choose_smoothinfer_cpu_threads(cpu_count: int | None = None) -> int:
    """Choose optimal CPU SIMD thread count (physical cores on SMT hosts)."""
    cpus = cpu_count if cpu_count is not None else (os.cpu_count() or 4)
    return max(1, cpus // 2 if cpus >= 8 else cpus)


def _run_cmd(args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    if not shutil.which(args[0]) and not Path(args[0]).is_file():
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


def _http_get_json(url: str, *, timeout: float = 2.0) -> dict[str, Any] | list[Any] | None:
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, ValueError):
        return None


def _http_health_ok(url: str, *, timeout: float = 1.5) -> bool:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= int(getattr(resp, "status", 200)) < 300
    except (OSError, urllib.error.URLError):
        return False


def discover_smoothinfer_installation(
    *,
    binary_path: Path = DEFAULT_SMOOTHINFER_BIN,
    backends_dir: Path = DEFAULT_SMOOTHINFER_BACKENDS_DIR,
) -> dict[str, Any]:
    """Discover installed Smoothinfer binary, version, backend plugins, and XDNA AIE2 kernels."""
    installed = binary_path.is_file()
    version = ""
    if installed:
        rc, out, err = _run_cmd([str(binary_path), "--version"], timeout=5.0)
        raw = (out or err).strip()
        if rc == 0 and raw:
            version = raw.splitlines()[0]

    search_dirs = [
        backends_dir,
        binary_path.parent / "backends",
        binary_path.parent.parent / "lib/smoothinfer/backends",
    ]
    found_plugins: set[str] = set()
    resolved_dir: Path | None = None
    xdna_kernels = False
    for d in search_dirs:
        if not d.is_dir():
            continue
        matches = sorted(p.name for p in d.glob("libsi_*.so"))
        if matches and resolved_dir is None:
            resolved_dir = d
        found_plugins.update(matches)
        if (d / "xdna_kernels/npu1").is_dir():
            xdna_kernels = True

    backends: list[str] = []
    if installed:
        backends.append("cpu")
    for soname, bname, _pkg in PLUGIN_TO_BACKEND:
        if soname in found_plugins:
            backends.append(bname)

    return {
        "installed": installed,
        "binary_path": str(binary_path),
        "version": version,
        "backends_dir": str(resolved_dir or backends_dir),
        "backends": backends,
        "plugins": sorted(found_plugins),
        "xdna_kernels_present": xdna_kernels,
        "supported_formats": list(SUPPORTED_SMOOTHINFER_FORMATS),
    }


def probe_smoothinfer_devices(
    *,
    binary_path: Path = DEFAULT_SMOOTHINFER_BIN,
    backends_dir: Path = DEFAULT_SMOOTHINFER_BACKENDS_DIR,
    live_port: int | None = None,
    reprobe: bool = False,
) -> dict[str, Any]:
    """Probe Smoothinfer's heterogeneous GPU/NPU/CPU topology via live /v1/devices or CLI."""
    if live_port is not None and not reprobe:
        live = _http_get_json(f"http://127.0.0.1:{live_port}/v1/devices", timeout=2.0)
        if isinstance(live, dict):
            return {"source": "live_http", **live}
        if isinstance(live, list):
            return {"source": "live_http", "devices": live}

    if not binary_path.is_file():
        return {"source": "unavailable", "devices": [], "error": f"{binary_path} not installed"}

    cmd = [str(binary_path), "--devices", "--json"]
    if not reprobe:
        cmd.append("--no-probe")
    if backends_dir.is_dir():
        cmd.extend(["--backends-dir", str(backends_dir)])
    rc, out, err = _run_cmd(cmd, timeout=20.0)
    if rc != 0 or not out:
        return {"source": "cli_error", "devices": [], "error": err or f"exit {rc}"}
    try:
        parsed = json.loads(out)
        if isinstance(parsed, dict):
            return {"source": "cli", **parsed}
        return {"source": "cli", "devices": parsed}
    except ValueError as exc:
        return {"source": "cli_error", "devices": [], "error": str(exc)}


def inspect_smoothinfer_service(unit: str = SMOOTHINFER_SERVICE_UNIT) -> dict[str, Any]:
    """Inspect enabled and active state of a Smoothinfer systemd unit."""
    rc_en, out_en, err_en = _run_cmd(["systemctl", "is-enabled", unit], timeout=10.0)
    rc_ac, out_ac, err_ac = _run_cmd(["systemctl", "is-active", unit], timeout=10.0)
    enabled_state = out_en or err_en or ("unknown" if rc_en != 0 else "enabled")
    active_state = out_ac or err_ac or ("unknown" if rc_ac != 0 else "active")
    return {
        "unit": unit,
        "enabled": rc_en == 0 and enabled_state == "enabled",
        "active": rc_ac == 0 and active_state == "active",
        "enabled_state": enabled_state,
        "active_state": active_state,
    }


def load_smoothinfer_config(
    config_path: Path = DEFAULT_SMOOTHINFER_CONFIG_PATH,
) -> dict[str, Any]:
    """Load persisted Smoothinfer appliance configuration JSON if present."""
    if not config_path.is_file():
        return {}
    try:
        loaded = json.loads(config_path.read_text(encoding="utf-8", errors="replace"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def inspect_smoothinfer(
    *,
    config_path: Path = DEFAULT_SMOOTHINFER_CONFIG_PATH,
    binary_path: Path = DEFAULT_SMOOTHINFER_BIN,
    backends_dir: Path = DEFAULT_SMOOTHINFER_BACKENDS_DIR,
    unit: str = SMOOTHINFER_SERVICE_UNIT,
    probe_live: bool = True,
) -> dict[str, Any]:
    """Inspect full first-class Smoothinfer status: installation, config, live models, 3-slot banks, and services."""
    inst = discover_smoothinfer_installation(binary_path=binary_path, backends_dir=backends_dir)
    cfg = load_smoothinfer_config(config_path)
    port = int(cfg.get("port") or DEFAULT_SMOOTHINFER_PORT)
    base_url = f"http://127.0.0.1:{port}"

    an_cfg = cfg.get("aimee_native") if isinstance(cfg.get("aimee_native"), dict) else {}
    bridge_port = int(an_cfg.get("listen_port") or default_aimee_native_port(port))
    ingest_configured = bool(an_cfg.get("ingest_conversations", True))

    live_healthy = False
    live_models: list[str] = []
    native_banks: list[Any] = []
    bridge_telemetry: dict[str, Any] | None = None
    if probe_live:
        live_healthy = _http_health_ok(f"{base_url}/health", timeout=1.5)
        if live_healthy:
            models_doc = _http_get_json(f"{base_url}/v1/models", timeout=2.0)
            if isinstance(models_doc, dict) and isinstance(models_doc.get("data"), list):
                live_models = [
                    str(item["id"]).strip()
                    for item in models_doc["data"]
                    if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
                ]
            banks_doc = _http_get_json(f"{base_url}/v1/native/banks", timeout=2.0)
            if isinstance(banks_doc, dict) and isinstance(banks_doc.get("banks"), list):
                native_banks = banks_doc["banks"]
            elif isinstance(banks_doc, list):
                native_banks = banks_doc
        tel_doc = _http_get_json(f"http://127.0.0.1:{bridge_port}/v1/native/telemetry", timeout=1.0)
        if isinstance(tel_doc, dict):
            bridge_telemetry = tel_doc

    return {
        "schema_version": 1,
        "installed": inst["installed"],
        "binary_path": inst["binary_path"],
        "version": inst["version"],
        "backends_dir": inst["backends_dir"],
        "backends": inst["backends"],
        "plugins": inst["plugins"],
        "xdna_kernels_present": inst["xdna_kernels_present"],
        "supported_formats": inst["supported_formats"],
        "config_path": str(config_path),
        "config_exists": config_path.is_file(),
        "config": cfg,
        "port": port,
        "unix_socket": str(cfg.get("unix_socket") or DEFAULT_SMOOTHINFER_SOCKET),
        "live": {
            "healthy": live_healthy,
            "endpoint": f"{base_url}/v1",
            "models": live_models,
            "native_banks": native_banks,
            "native_bank_count": len(native_banks),
            "conversation_ingest": {
                "enabled": bool(
                    bridge_telemetry.get("ingest_conversations_enabled")
                    if isinstance(bridge_telemetry, dict) and "ingest_conversations_enabled" in bridge_telemetry
                    else ingest_configured
                ),
                "bridge_port": bridge_port,
                "aimee_transport": (
                    str(bridge_telemetry.get("aimee_transport"))
                    if isinstance(bridge_telemetry, dict) and bridge_telemetry.get("aimee_transport")
                    else "unix"
                ),
                "telemetry": (
                    bridge_telemetry.get("conversation_ingest")
                    if isinstance(bridge_telemetry, dict)
                    and isinstance(bridge_telemetry.get("conversation_ingest"), dict)
                    else None
                ),
            },
        },
        "service": inspect_smoothinfer_service(unit=unit),
        "aimee_native_service": inspect_smoothinfer_service(unit=AIMEE_NATIVE_SMOOTHINFER_UNIT),
    }


def validate_smoothinfer_config(cfg: dict[str, Any]) -> list[str]:
    """Validate Smoothinfer appliance configuration fields strictly."""
    errors: list[str] = []
    if not isinstance(cfg, dict):
        return ["configuration must be a JSON object"]

    model_path = str(cfg.get("model") or "").strip()
    if not model_path:
        errors.append("field 'model' must be a non-empty path to a supported checkpoint or directory")

    port = cfg.get("port", DEFAULT_SMOOTHINFER_PORT)
    if isinstance(port, bool) or not isinstance(port, int) or port < 0 or port > 65535:
        errors.append("field 'port' must be an integer between 0 and 65535")

    kv_raw = str(cfg.get("kv_dtype", "nvfp4"))
    if normalize_smoothinfer_kv_dtype(kv_raw) is None:
        errors.append(
            f"invalid kv_dtype {kv_raw!r}; expected one of {', '.join(VALID_SMOOTHINFER_KV_DTYPES)}"
        )

    for int_field, lo in (
        ("max_seq_len", 128),
        ("max_batch_size", 1),
        ("prefill_chunk", 32),
        ("max_kv_slots", 1),
    ):
        if int_field in cfg and cfg[int_field] is not None:
            v = cfg[int_field]
            if isinstance(v, bool) or not isinstance(v, int) or v < lo:
                errors.append(f"field '{int_field}' must be an integer >= {lo}")

    if "mtp" in cfg and cfg["mtp"] is not None:
        v = cfg["mtp"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 5:
            errors.append("field 'mtp' must be an integer between 0 and 5")

    if "vram_reserve_mib" in cfg and cfg["vram_reserve_mib"] is not None:
        v = cfg["vram_reserve_mib"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 65536:
            errors.append("field 'vram_reserve_mib' must be an integer between 0 and 65536")

    if bool(cfg.get("prefill_devices")) != bool(cfg.get("decode_devices")):
        errors.append("disaggregated mode requires both 'prefill_devices' and 'decode_devices'")

    return errors


def build_smoothinfer_service_argv_and_env(
    cfg: dict[str, Any],
    *,
    binary_path: Path = DEFAULT_SMOOTHINFER_BIN,
    backends_dir: Path = DEFAULT_SMOOTHINFER_BACKENDS_DIR,
    therock_root: Path = Path("/opt/smoothllm/therock"),
) -> tuple[list[str], dict[str, str]]:
    """Render canonical Smoothinfer --serve argv and unit-scoped environment."""
    port = int(cfg.get("port", DEFAULT_SMOOTHINFER_PORT))
    host = str(cfg.get("host") or "127.0.0.1").strip()
    model_path = str(cfg.get("model") or "").strip()
    alias = str(cfg.get("alias") or Path(model_path).stem or "default").strip()
    kv_dtype = normalize_smoothinfer_kv_dtype(str(cfg.get("kv_dtype", "nvfp4"))) or "nvfp4"
    max_seq_len = int(cfg.get("max_seq_len", 32768))
    max_batch_size = int(cfg.get("max_batch_size", 4))
    prefill_chunk = int(cfg.get("prefill_chunk", 512))
    max_kv_slots = int(cfg.get("max_kv_slots", 12))
    devices_use = str(cfg.get("devices_use") or "").strip()
    unix_socket = cfg.get("unix_socket", str(DEFAULT_SMOOTHINFER_SOCKET))

    argv: list[str] = [
        str(binary_path),
        "--serve",
        "--model",
        model_path,
        "--alias",
        alias,
        "--host",
        host,
        "--port",
        str(port),
        "--backends-dir",
        str(backends_dir),
        "--max-seq-len",
        str(max_seq_len),
        "--max-batch-size",
        str(max_batch_size),
        "--prefill-chunk",
        str(prefill_chunk),
        "--max-kv-slots",
        str(max_kv_slots),
        "--kv-dtype",
        kv_dtype,
    ]
    if isinstance(unix_socket, str) and unix_socket.strip():
        argv.extend(["--unix-socket", unix_socket.strip()])
    if devices_use:
        argv.extend(["--devices-use", devices_use])
    if cfg.get("tp"):
        argv.append("--tp")
    elif cfg.get("auto_parallel"):
        argv.append("--auto-parallel")
    if cfg.get("split"):
        argv.extend(["--split", str(cfg["split"])])
    if cfg.get("prefill_devices") and cfg.get("decode_devices"):
        argv.extend(
            [
                "--prefill-devices",
                str(cfg["prefill_devices"]),
                "--decode-devices",
                str(cfg["decode_devices"]),
            ]
        )
    mtp = int(cfg.get("mtp", 0) or 0)
    if mtp > 0:
        argv.extend(["--mtp", str(mtp)])
    if cfg.get("npu_hybrid"):
        argv.append("--npu-hybrid")
        if cfg.get("npu_prefill_thresh") is not None:
            argv.extend(["--npu-prefill-thresh", str(int(cfg["npu_prefill_thresh"]))])
    if cfg.get("apu_hybrid"):
        argv.append("--apu-hybrid")
        if cfg.get("apu_cpu_frac") is not None:
            argv.extend(["--apu-cpu-frac", str(float(cfg["apu_cpu_frac"]))])

    threads = int(cfg.get("threads") or choose_smoothinfer_cpu_threads())
    _, ram_env, _ = resolve_ram_bank_env(
        {"ram_banks": int(cfg.get("ram_banks", DEFAULT_RAM_BANKS))},
    )
    env: dict[str, str] = {
        "SMOOTHINFER_BACKENDS_DIR": str(backends_dir),
        "SI_CPU_THREADS": str(max(1, threads)),
        "MALLOC_ARENA_MAX": "2",
        "GPU_MAX_ALLOC_PERCENT": "100",
        "GPU_MAX_HEAP_SIZE": "100",
        "XDG_CACHE_HOME": "/var/lib/smoothllm/cache",
        "MESA_SHADER_CACHE_DIR": "/var/lib/smoothllm/cache/mesa",
        "MESA_SHADER_CACHE_MAX_SIZE": "2G",
        "AMD_COMGR_CACHE_DIR": "/var/lib/smoothllm/cache/comgr",
        "CUDA_CACHE_PATH": "/var/lib/smoothllm/cache/cuda",
        "CUDA_CACHE_MAXSIZE": "2147483648",
        **ram_env,
    }
    if cfg.get("vram_reserve_mib") is not None:
        env["SI_VRAM_RESERVE_MIB"] = str(int(cfg["vram_reserve_mib"]))
    if therock_root.is_dir():
        env["ROCM_PATH"] = str(therock_root)
        env["LD_LIBRARY_PATH"] = f"{therock_root}/lib:{therock_root}/lib64"
    return argv, env


def _atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing to write through symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".smoothinfer-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def configure_smoothinfer(
    config: dict[str, Any],
    *,
    restart: bool = True,
    dry_run: bool = False,
    config_path: Path = DEFAULT_SMOOTHINFER_CONFIG_PATH,
    env_path: Path = DEFAULT_SMOOTHINFER_ENV_PATH,
    aimee_native_env_path: Path | None = None,
    binary_path: Path = DEFAULT_SMOOTHINFER_BIN,
    backends_dir: Path = DEFAULT_SMOOTHINFER_BACKENDS_DIR,
    therock_root: Path = Path("/opt/smoothllm/therock"),
    aimee_native_bin: Path = DEFAULT_AIMEE_NATIVE_BIN,
) -> dict[str, Any]:
    """Validate and atomically persist Smoothinfer config, systemd env, and bound aimee-native 3-slot env."""
    merged = {**load_smoothinfer_config(config_path), **config}
    errors = validate_smoothinfer_config(merged)
    if errors:
        raise ValueError("; ".join(errors))

    argv, env = build_smoothinfer_service_argv_and_env(
        merged,
        binary_path=binary_path,
        backends_dir=backends_dir,
        therock_root=therock_root,
    )
    args_str = " ".join(shlex.quote(tok) for tok in argv[1:])
    env_lines = [f'{k}="{v}"' for k, v in sorted(env.items())]
    env_lines.append(f'SMOOTHINFER_ARGS="{args_str}"')
    rendered_env = "\n".join(env_lines) + "\n"

    # Tightly bind aimee-native-smoothinfer.service when the configured model matches a supported 3-slot model
    port = int(merged.get("port", DEFAULT_SMOOTHINFER_PORT))
    model_hint = str(merged.get("alias") or Path(str(merged.get("model") or "")).stem)
    an_match = match_aimee_native_model(
        {
            "aimee_native_adapter_id": merged.get("aimee_native_adapter_id"),
            "general.name": model_hint,
            "architecture": str(merged.get("architecture") or model_hint),
        },
        aimee_native_installed=True,
        engine_id="smoothinfer",
    )
    an_policy = AimeeNativePolicy.from_dict(
        merged.get("aimee_native") if isinstance(merged.get("aimee_native"), dict) else None,
        default_enabled=an_match.supported,
    )
    bridge_spec: dict[str, Any] | None = None
    rendered_an_env = ""
    if an_match.supported and an_match.adapter_id and an_policy.enabled and port > 0:
        bridge_spec = build_aimee_native_bridge_spec(
            deployment_id="smoothinfer",
            engine_id="smoothinfer",
            adapter_id=an_match.adapter_id,
            upstream_port=port,
            policy=an_policy,
            aimee_native_bin=aimee_native_bin,
        )
        an_args_str = " ".join(shlex.quote(tok) for tok in bridge_spec["argv"][1:])
        ingest_flag_val = "1" if an_policy.ingest_conversations else "0"
        rendered_an_env = (
            f'AIMEE_HOME="{bridge_spec["env"]["AIMEE_HOME"]}"\n'
            f'AIMEE_EMBEDDED_SOCKET="{bridge_spec["env"]["AIMEE_EMBEDDED_SOCKET"]}"\n'
            f'AIMEE_CLIENT_PROFILE_DIR="{an_policy.profile_dir}"\n'
            f'AIMEE_NATIVE_INGEST_CONVERSATIONS="{ingest_flag_val}"\n'
            f'AIMEE_NATIVE_ARGS="{an_args_str}"\n'
        )
        merged["aimee_native"] = {
            **an_policy.to_dict(),
            "adapter_id": an_match.adapter_id,
            "listen_port": an_policy.listen_port if an_policy.listen_port is not None else default_aimee_native_port(port),
            "three_slot_banks": True,
        }

    rendered_json = json.dumps(merged, indent=2) + "\n"
    an_env_target = aimee_native_env_path or (
        env_path.parent / "aimee-native-smoothinfer"
        if env_path != DEFAULT_SMOOTHINFER_ENV_PATH
        else DEFAULT_AIMEE_NATIVE_SMOOTHINFER_ENV_PATH
    )

    service_res: dict[str, Any] | None = None
    if not dry_run:
        _atomic_write_text(config_path, rendered_json, mode=0o644)
        _atomic_write_text(env_path, rendered_env, mode=0o644)
        if bridge_spec and rendered_an_env:
            _atomic_write_text(an_env_target, rendered_an_env, mode=0o644)
        elif an_env_target.is_file() and not an_env_target.is_symlink():
            an_env_target.unlink(missing_ok=True)
        # Keep co-located Embedded Aimee models.json and UDS config synchronized on system installs
        if config_path == DEFAULT_SMOOTHINFER_CONFIG_PATH and Path("/var/lib/aimee").is_dir():
            try:
                from smoothllm.aimee_embedded import configure_embedded_aimee

                configure_embedded_aimee(
                    smoothinfer_config_path=config_path,
                    probe_live=False,
                    apply=True,
                )
            except Exception:
                pass
        if restart:
            service_res = control_smoothinfer_service(
                "restart",
                dry_run=False,
                aimee_native_env_path=an_env_target,
                start_bridge=bool(bridge_spec),
            )

    return {
        "ok": True,
        "dry_run": dry_run,
        "config_path": str(config_path),
        "env_path": str(env_path),
        "aimee_native_env_path": str(an_env_target) if bridge_spec else None,
        "config": merged,
        "argv": argv,
        "env": env,
        "aimee_native_bridge": bridge_spec,
        "service": service_res,
    }


def control_smoothinfer_service(
    action: str,
    *,
    dry_run: bool = False,
    unit: str = SMOOTHINFER_SERVICE_UNIT,
    aimee_native_env_path: Path = DEFAULT_AIMEE_NATIVE_SMOOTHINFER_ENV_PATH,
    start_bridge: bool | None = None,
) -> dict[str, Any]:
    """Control smoothinfer.service with ordered aimee-native-smoothinfer.service drain and restore."""
    if action not in VALID_SERVICE_ACTIONS:
        raise ValueError(f"action must be one of {', '.join(VALID_SERVICE_ACTIONS)}")
    should_start_bridge = (
        bool(start_bridge) if start_bridge is not None else aimee_native_env_path.is_file()
    )
    commands: list[list[str]] = []
    if action in ("stop", "restart"):
        commands.append(["systemctl", "stop", AIMEE_NATIVE_SMOOTHINFER_UNIT])
    commands.append(["systemctl", action, unit])
    if action in ("start", "restart") and should_start_bridge:
        commands.append(["systemctl", "start", AIMEE_NATIVE_SMOOTHINFER_UNIT])
    if dry_run:
        return {"ok": True, "dry_run": True, "unit": unit, "action": action, "commands": commands}

    last_rc = 0
    last_out = ""
    last_err = ""
    for cmd in commands:
        rc, out, err = _run_cmd(cmd, timeout=30.0)
        # Ignore stop/start failure on optional bridge unit when not installed/active
        if cmd[-1] == AIMEE_NATIVE_SMOOTHINFER_UNIT and rc != 0:
            continue
        last_rc, last_out, last_err = rc, out, err
        if rc != 0:
            raise RuntimeError(err or out or f"systemctl {action} {unit} failed (rc={rc})")
    return {
        "ok": last_rc == 0,
        "dry_run": False,
        "unit": unit,
        "action": action,
        "stdout": last_out,
        "stderr": last_err,
    }
