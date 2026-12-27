"""First-class Aimee and aimee-native registry, model matcher, and bridge builder.

Implements ADR-0007:
- Canonical SUPPORTED_MODELS registry matching RakuenSoftware/aimee-native
- Checkpoint metadata matching (no brittle filename-only guessing)
- Default-on Enable Aimee Native intent resolution on supported models
- Strict owner-only (0600, non-symlink) mTLS profile verification without reading secrets
- Multi-engine aimee-native bridge launch specs (serve-radiance, serve-smoothinfer, serve-llamacpp)
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_AIMEE_CLI_BIN = Path("/usr/bin/aimee")
DEFAULT_AIMEE_EMBEDDED_BIN = Path("/usr/bin/aimee-embedded")
DEFAULT_AIMEE_NATIVE_BIN = Path("/usr/bin/aimee-native")
DEFAULT_AIMEE_EMBEDDED_INSTALLER = Path("/usr/bin/aimee-embedded-install")
DEFAULT_AIMEE_HOME_DIR = Path("/var/lib/aimee")
DEFAULT_AIMEE_EMBEDDED_SOCKET = DEFAULT_AIMEE_HOME_DIR / "aimee-http.sock"
DEFAULT_AIMEE_PROFILE_DIR = Path("/var/lib/smoothllm/aimee-client")
DEFAULT_AIMEE_NATIVE_ROOT = Path("/var/lib/smoothllm/aimee-native")
DEFAULT_AIMEE_SLOTS_ROOT = DEFAULT_AIMEE_NATIVE_ROOT / "slots"
DEFAULT_INFERENCE_PORT = 8000
DEFAULT_AIMEE_NATIVE_PORT = 8001
DEFAULT_AIMEE_WEB_PORT = 8444
DEFAULT_AIMEE_WEB_BASE_PATH = "/aimee-app"
AIMEE_SERVER_UNIT = "smoothllm-aimee-server.service"

VALID_MEMORY_STORES = ("all", "user", "kb")
DEFAULT_LIMIT_TOKENS = 2048
MIN_LIMIT_TOKENS = 64
MAX_LIMIT_TOKENS = 8192
DEFAULT_NATIVE_BUDGET_TOKENS = 16384
DEFAULT_LRU_BANKS = 8


@dataclass(frozen=True)
class SupportedAimeeModel:
    adapter_id: str
    display_name: str
    family: str
    architecture_summary: str
    is_hybrid_deltanet: bool
    recommended_prefix_cache_mib: int
    checkpoint_slots: int
    estimated_slot_snapshot_bytes: int
    default_qualification_tier: str
    expected_hidden_sizes: tuple[int, ...] = ()
    expected_num_layers: tuple[int, ...] = ()
    is_moe: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "display_name": self.display_name,
            "family": self.family,
            "architecture_summary": self.architecture_summary,
            "is_hybrid_deltanet": self.is_hybrid_deltanet,
            "recommended_prefix_cache_mib": self.recommended_prefix_cache_mib,
            "checkpoint_slots": self.checkpoint_slots,
            "estimated_slot_snapshot_bytes": self.estimated_slot_snapshot_bytes,
            "default_qualification_tier": self.default_qualification_tier,
            "is_moe": self.is_moe,
        }


SUPPORTED_AIMEE_MODELS: tuple[SupportedAimeeModel, ...] = (
    SupportedAimeeModel(
        adapter_id="gemma4-e2b",
        display_name="Gemma4 E2B",
        family="gemma4",
        architecture_summary="Attention + shared KV",
        is_hybrid_deltanet=False,
        recommended_prefix_cache_mib=1024,
        checkpoint_slots=0,
        estimated_slot_snapshot_bytes=128 * 1024 * 1024,
        default_qualification_tier="upstream_supported",
        expected_hidden_sizes=(1536, 2048),
        expected_num_layers=(35,),
    ),
    SupportedAimeeModel(
        adapter_id="gemma4-e4b",
        display_name="Gemma4 E4B",
        family="gemma4",
        architecture_summary="Attention + shared KV",
        is_hybrid_deltanet=False,
        recommended_prefix_cache_mib=1024,
        checkpoint_slots=0,
        estimated_slot_snapshot_bytes=256 * 1024 * 1024,
        default_qualification_tier="upstream_supported",
        expected_hidden_sizes=(2560,),
        expected_num_layers=(42,),
    ),
    SupportedAimeeModel(
        adapter_id="gemma4-12b",
        display_name="Gemma4 12B",
        family="gemma4",
        architecture_summary="Sliding + global Attention",
        is_hybrid_deltanet=False,
        recommended_prefix_cache_mib=2048,
        checkpoint_slots=0,
        estimated_slot_snapshot_bytes=512 * 1024 * 1024,
        default_qualification_tier="upstream_supported",
        expected_hidden_sizes=(3840,),
        expected_num_layers=(48,),
    ),
    SupportedAimeeModel(
        adapter_id="gemma4-26b",
        display_name="Gemma4 26B A4B",
        family="gemma4",
        architecture_summary="MoE Attention",
        is_hybrid_deltanet=False,
        recommended_prefix_cache_mib=2048,
        checkpoint_slots=0,
        estimated_slot_snapshot_bytes=512 * 1024 * 1024,
        default_qualification_tier="upstream_supported",
        expected_hidden_sizes=(2816, 3072),
        expected_num_layers=(30, 32),
        is_moe=True,
    ),
    SupportedAimeeModel(
        adapter_id="qwen3-8-27b",
        display_name="Qwen 3.8 27B",
        family="qwen",
        architecture_summary="Hybrid Attention + Gated DeltaNet",
        is_hybrid_deltanet=True,
        recommended_prefix_cache_mib=3072,
        checkpoint_slots=32,
        estimated_slot_snapshot_bytes=768 * 1024 * 1024,
        default_qualification_tier="upstream_supported",
        expected_hidden_sizes=(5120,),
        expected_num_layers=(64,),
    ),
    SupportedAimeeModel(
        adapter_id="qwen4-35b-a3b",
        display_name="Qwen4 35B A3B",
        family="qwen",
        architecture_summary="Hybrid MoE Attention + Gated DeltaNet + PLE",
        is_hybrid_deltanet=True,
        recommended_prefix_cache_mib=4096,
        checkpoint_slots=32,
        estimated_slot_snapshot_bytes=1024 * 1024 * 1024,
        default_qualification_tier="physically_qualified",
        expected_hidden_sizes=(2048, 4096),
        expected_num_layers=(40, 48),
        is_moe=True,
    ),
    SupportedAimeeModel(
        adapter_id="muse-glimmer-1.5-30b",
        display_name="Muse Glimmer 1.5 30B",
        family="muse",
        architecture_summary="MoE Attention (ATEM)",
        is_hybrid_deltanet=False,
        recommended_prefix_cache_mib=2048,
        checkpoint_slots=0,
        estimated_slot_snapshot_bytes=512 * 1024 * 1024,
        default_qualification_tier="upstream_supported",
        expected_hidden_sizes=(2048, 4096),
        expected_num_layers=(32, 48),
        is_moe=True,
    ),
    SupportedAimeeModel(
        adapter_id="nemochonk-nano-95b",
        display_name="NemoChonk Nano 95B",
        family="nemochonk",
        architecture_summary="Hybrid MoE Attention (Mistral Tekken v15)",
        is_hybrid_deltanet=True,
        recommended_prefix_cache_mib=4096,
        checkpoint_slots=32,
        estimated_slot_snapshot_bytes=1024 * 1024 * 1024,
        default_qualification_tier="upstream_supported",
        expected_hidden_sizes=(4096, 5120),
        expected_num_layers=(40, 56),
        is_moe=True,
    ),
    SupportedAimeeModel(
        adapter_id="inkling-2-mini",
        display_name="Inkling 2 Mini",
        family="inkling2",
        architecture_summary="Hybrid Attention (Inkling2)",
        is_hybrid_deltanet=False,
        recommended_prefix_cache_mib=1024,
        checkpoint_slots=0,
        estimated_slot_snapshot_bytes=256 * 1024 * 1024,
        default_qualification_tier="upstream_supported",
        expected_hidden_sizes=(2048, 2560),
        expected_num_layers=(24, 32),
        is_moe=False,
    ),
)

SUPPORTED_MODELS_BY_ID: dict[str, SupportedAimeeModel] = {
    m.adapter_id: m for m in SUPPORTED_AIMEE_MODELS
}

UNSUPPORTED_MODEL_EXPLANATION = (
    "Aimee Native is currently supported for Gemma4 E2B/E4B/12B/26B, Qwen 3.8 27B, "
    "Qwen4 35B A3B, Muse Glimmer 1.5 30B, NemoChonk Nano 95B, and Inkling 2 Mini; "
    "standard inference will run without native memory banks."
)


@dataclass(frozen=True)
class AimeeNativeMatch:
    supported: bool
    adapter_id: str | None
    default_enabled: bool
    qualification_tier: str
    is_hybrid_deltanet: bool
    recommended_prefix_cache_mib: int
    checkpoint_slots: int
    estimated_slot_snapshot_bytes: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "supported": self.supported,
            "adapter_id": self.adapter_id,
            "default_enabled": self.default_enabled,
            "qualification_tier": self.qualification_tier,
            "is_hybrid_deltanet": self.is_hybrid_deltanet,
            "recommended_prefix_cache_mib": self.recommended_prefix_cache_mib,
            "checkpoint_slots": self.checkpoint_slots,
            "estimated_slot_snapshot_bytes": self.estimated_slot_snapshot_bytes,
            "reason": self.reason,
        }


def _validate_listen_host(raw: Any) -> str:
    host = str(raw if raw is not None else "127.0.0.1").strip()
    if not host:
        return "127.0.0.1"
    if host == "localhost":
        return host
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError as exc:
        raise ValueError(
            f"aimee_native.listen_host must be an IP address or 'localhost', got {host!r}"
        ) from exc


@dataclass(frozen=True)
class AimeeNativePolicy:
    enabled: bool = True
    store: str = "all"
    limit_tokens: int = DEFAULT_LIMIT_TOKENS
    native_tools: bool = True
    native_budget_tokens: int = DEFAULT_NATIVE_BUDGET_TOKENS
    warm_on_cold: bool = True
    ingest_conversations: bool = True
    listen_host: str = "127.0.0.1"
    listen_port: int | None = None
    profile_dir: str = str(DEFAULT_AIMEE_PROFILE_DIR)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None, *, default_enabled: bool) -> AimeeNativePolicy:
        data = raw if isinstance(raw, dict) else {}
        enabled = default_enabled if "enabled" not in data else bool(data["enabled"])
        store = str(data.get("store", "all"))
        if store not in VALID_MEMORY_STORES:
            raise ValueError(
                f"aimee_native.store must be one of {', '.join(VALID_MEMORY_STORES)}"
            )
        limit_tokens = int(data.get("limit_tokens", DEFAULT_LIMIT_TOKENS))
        if limit_tokens < MIN_LIMIT_TOKENS or limit_tokens > MAX_LIMIT_TOKENS:
            raise ValueError(
                f"aimee_native.limit_tokens must be between {MIN_LIMIT_TOKENS} and {MAX_LIMIT_TOKENS}"
            )
        native_budget_tokens = int(
            data.get("native_budget_tokens", DEFAULT_NATIVE_BUDGET_TOKENS)
        )
        if native_budget_tokens < 256 or native_budget_tokens > 131072:
            raise ValueError("aimee_native.native_budget_tokens must be between 256 and 131072")
        listen_host = _validate_listen_host(data.get("listen_host", "127.0.0.1"))
        listen_port = data.get("listen_port")
        if listen_port is not None:
            listen_port = int(listen_port)
            if listen_port < 1024 or listen_port > 65535:
                raise ValueError("aimee_native.listen_port must be between 1024 and 65535")
        return cls(
            enabled=enabled,
            store=store,
            limit_tokens=limit_tokens,
            native_tools=bool(data.get("native_tools", True)),
            native_budget_tokens=native_budget_tokens,
            warm_on_cold=bool(data.get("warm_on_cold", True)),
            ingest_conversations=bool(data.get("ingest_conversations", True)),
            listen_host=listen_host,
            listen_port=listen_port,
            profile_dir=str(data.get("profile_dir") or DEFAULT_AIMEE_PROFILE_DIR),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "store": self.store,
            "limit_tokens": self.limit_tokens,
            "native_tools": self.native_tools,
            "native_budget_tokens": self.native_budget_tokens,
            "warm_on_cold": self.warm_on_cold,
            "ingest_conversations": self.ingest_conversations,
            "listen_host": self.listen_host,
            "listen_port": self.listen_port,
            "profile_dir": self.profile_dir,
        }


def _normalize_token(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")


def match_aimee_native_model(
    metadata: dict[str, Any],
    *,
    aimee_native_installed: bool = True,
    engine_id: str | None = None,
) -> AimeeNativeMatch:
    """Match structured checkpoint metadata against SUPPORTED_AIMEE_MODELS.

    Checks explicit adapter ID, Hugging Face / GGUF / RAD architecture & layer topology
    rather than relying on filename heuristics alone.
    """
    explicit = metadata.get("aimee_native_adapter_id") or metadata.get("canonical_model_id")
    matched: SupportedAimeeModel | None = None

    if isinstance(explicit, str) and explicit in SUPPORTED_MODELS_BY_ID:
        matched = SUPPORTED_MODELS_BY_ID[explicit]

    if matched is None:
        arch = _normalize_token(
            str(
                metadata.get("architecture")
                or metadata.get("model_type")
                or metadata.get("general.architecture")
                or ""
            )
        )
        family_hint = _normalize_token(
            str(metadata.get("model_family") or metadata.get("general.name") or "")
        )
        num_layers = metadata.get("num_hidden_layers") or metadata.get("block_count")
        hidden_size = metadata.get("hidden_size") or metadata.get("embedding_length")
        num_experts = (
            metadata.get("num_local_experts")
            or metadata.get("expert_count")
            or metadata.get("num_experts")
            or 0
        )
        has_deltanet = bool(
            metadata.get("linear_num_key_heads")
            or metadata.get("deltanet_layers")
            or metadata.get("has_gated_deltanet")
            or metadata.get("has_deltanet")
            or "qwen4" in arch
            or "qwen3-8" in arch
            or "qwen35" in arch
        )
        has_ple = bool(
            metadata.get("per_layer_embeddings")
            or metadata.get("ple_dim")
            or metadata.get("has_ple")
        )

        # Gemma4 topology matching
        if "gemma4" in arch or "gemma4" in family_hint:
            if int(num_experts) > 1 or "26b" in family_hint:
                matched = SUPPORTED_MODELS_BY_ID["gemma4-26b"]
            elif num_layers == 48 or hidden_size == 3840 or "12b" in family_hint:
                matched = SUPPORTED_MODELS_BY_ID["gemma4-12b"]
            elif num_layers == 42 or hidden_size == 2560 or "e4b" in family_hint:
                matched = SUPPORTED_MODELS_BY_ID["gemma4-e4b"]
            elif num_layers == 35 or hidden_size in (1536, 2048) or "e2b" in family_hint:
                matched = SUPPORTED_MODELS_BY_ID["gemma4-e2b"]

        # Qwen 3.8 27B / Qwen4 35B A3B topology matching
        elif "qwen" in arch or "qwen" in family_hint:
            if (int(num_experts) > 1 and (has_deltanet or has_ple or "qwen4" in arch or "qwen4" in family_hint)) or (
                "qwen4" in arch and "35b" in family_hint
            ) or "qwen4-35b-a3b" in family_hint or "qwen4exp" in arch:
                matched = SUPPORTED_MODELS_BY_ID["qwen4-35b-a3b"]
            elif (has_deltanet and num_layers == 64 and hidden_size == 5120) or (
                "qwen3-8-27b" in family_hint or "qwen38-27b" in family_hint
            ):
                matched = SUPPORTED_MODELS_BY_ID["qwen3-8-27b"]

        # Muse Glimmer 1.5 30B (ATEM) topology matching
        elif (
            "muse" in arch
            or "glimmer" in arch
            or "muse" in family_hint
            or "glimmer" in family_hint
        ):
            matched = SUPPORTED_MODELS_BY_ID["muse-glimmer-1.5-30b"]

        # NemoChonk Nano 95B (Mistral Tekken v15) topology matching
        elif "nemochonk" in arch or "nemochonk" in family_hint:
            matched = SUPPORTED_MODELS_BY_ID["nemochonk-nano-95b"]

        # Inkling 2 Mini (Inkling2) topology matching
        elif "inkling" in arch or "inkling" in family_hint:
            matched = SUPPORTED_MODELS_BY_ID["inkling-2-mini"]

    if matched is None:
        return AimeeNativeMatch(
            supported=False,
            adapter_id=None,
            default_enabled=False,
            qualification_tier="unsupported",
            is_hybrid_deltanet=False,
            recommended_prefix_cache_mib=0,
            checkpoint_slots=0,
            estimated_slot_snapshot_bytes=0,
            reason=UNSUPPORTED_MODEL_EXPLANATION,
        )

    # Honesty rule (ADR-0002 & ADR-0007): only qwen4-35b-a3b + radiance (when installed) is physically_qualified today
    if not aimee_native_installed:
        tier = "upstream_supported"
    elif matched.adapter_id == "qwen4-35b-a3b" and (not engine_id or engine_id == "radiance"):
        tier = "physically_qualified"
    elif engine_id == "smoothinfer":
        tier = "software_verified"
    else:
        tier = "package_built"

    return AimeeNativeMatch(
        supported=True,
        adapter_id=matched.adapter_id,
        default_enabled=bool(aimee_native_installed),
        qualification_tier=tier,
        is_hybrid_deltanet=matched.is_hybrid_deltanet,
        recommended_prefix_cache_mib=matched.recommended_prefix_cache_mib,
        checkpoint_slots=matched.checkpoint_slots,
        estimated_slot_snapshot_bytes=matched.estimated_slot_snapshot_bytes,
        reason=(
            f"Matched canonical Aimee Native model '{matched.adapter_id}' ({matched.display_name})."
            if aimee_native_installed
            else f"Matched '{matched.adapter_id}', but smoothllm-aimee-native is not installed."
        ),
    )


def verify_mtls_profile_dir(profile_dir: Path = DEFAULT_AIMEE_PROFILE_DIR) -> dict[str, Any]:
    """Verify Aimee mTLS profile file presence and strict 0600 non-symlink permissions.

    Never reads or returns key/certificate material.
    """
    required = ("remote.conf", "tls/client.crt", "tls/client.key", "remote-ca.pem")
    if not profile_dir.exists():
        return {
            "profile_dir": str(profile_dir),
            "enrolled": False,
            "secure": False,
            "issues": [f"profile directory does not exist: {profile_dir}"],
            "files": {},
        }

    issues: list[str] = []
    files: dict[str, dict[str, Any]] = {}
    if profile_dir.is_symlink():
        issues.append(f"profile directory must not be a symlink: {profile_dir}")

    for rel in required:
        path = profile_dir / rel
        try:
            exists = path.exists()
            is_sym = path.is_symlink()
        except PermissionError:
            issues.append(
                f"cannot stat {rel} without privileged hostctl (profile dir is 0700 smoothllm-aimee-native)"
            )
            files[rel] = {"present": None, "symlink": None, "mode": None}
            continue
        if not exists and not is_sym:
            issues.append(f"missing required mTLS file: {rel}")
            files[rel] = {"present": False, "symlink": False, "mode": None}
            continue
        try:
            lstat_res = os.lstat(path)
        except PermissionError:
            issues.append(f"permission denied inspecting {rel}")
            files[rel] = {"present": None, "symlink": None, "mode": None}
            continue
        is_link = stat.S_ISLNK(lstat_res.st_mode)
        is_reg = stat.S_ISREG(lstat_res.st_mode)
        mode_oct = stat.S_IMODE(lstat_res.st_mode)
        files[rel] = {
            "present": True,
            "symlink": is_link,
            "regular": is_reg,
            "mode": oct(mode_oct),
        }
        if is_link or not is_reg:
            issues.append(f"{rel} must be a regular non-symlink file")
        elif rel == "tls/client.key" and (mode_oct & 0o177) != 0:
            issues.append(f"{rel} has insecure permissions {oct(mode_oct)}; expected 0600")
        elif (mode_oct & 0o077) != 0:
            issues.append(f"{rel} is group/world accessible ({oct(mode_oct)}); expected 0600")

    return {
        "profile_dir": str(profile_dir),
        "enrolled": len(issues) == 0,
        "secure": len(issues) == 0,
        "issues": issues,
        "files": files,
    }


def verify_embedded_uds_socket(
    socket_path: Path = DEFAULT_AIMEE_EMBEDDED_SOCKET,
) -> dict[str, Any]:
    """Verify co-located aimee-embedded local Unix socket readiness (kernel SO_PEERCRED)."""
    issues: list[str] = []
    parent = socket_path.parent
    parent_mode: str | None = None
    if parent.is_symlink():
        issues.append(f"embedded socket parent directory must not be a symlink: {parent}")
    elif parent.exists():
        try:
            pst = os.lstat(parent)
            pmode = stat.S_IMODE(pst.st_mode)
            parent_mode = oct(pmode)
            if (pmode & 0o010) == 0:
                issues.append(
                    f"{parent} lacks group traverse bit ({parent_mode}); expected 0710 for local UDS"
                )
        except PermissionError:
            issues.append(f"permission denied inspecting {parent}")

    try:
        lst = os.lstat(socket_path)
    except FileNotFoundError:
        issues.append(f"embedded UDS socket not present: {socket_path}")
        return {
            "socket_path": str(socket_path),
            "ready": False,
            "exists": False,
            "is_socket": False,
            "mode": None,
            "parent_mode": parent_mode,
            "issues": issues,
        }
    except PermissionError:
        issues.append(f"permission denied inspecting {socket_path}")
        return {
            "socket_path": str(socket_path),
            "ready": False,
            "exists": None,
            "is_socket": None,
            "mode": None,
            "parent_mode": parent_mode,
            "issues": issues,
        }

    is_link = stat.S_ISLNK(lst.st_mode)
    is_sock = stat.S_ISSOCK(lst.st_mode)
    mode_oct = stat.S_IMODE(lst.st_mode)
    if is_link or not is_sock:
        issues.append(f"{socket_path} must be a non-symlink Unix domain socket")
    elif (mode_oct & 0o007) != 0:
        issues.append(f"{socket_path} is world-accessible ({oct(mode_oct)}); expected 0660")
    return {
        "socket_path": str(socket_path),
        "ready": len(issues) == 0,
        "exists": True,
        "is_socket": is_sock,
        "mode": oct(mode_oct),
        "parent_mode": parent_mode,
        "issues": issues,
    }


def _probe_binary_version(binary: Path) -> str | None:
    if not binary.is_file():
        return None
    try:
        proc = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return out.splitlines()[0] if out else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _probe_systemd_active(unit: str) -> str:
    if not shutil.which("systemctl"):
        return "unknown"
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", unit],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        return (proc.stdout or proc.stderr or "unknown").strip()
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def inspect_aimee_status(
    *,
    enrollment: dict[str, Any],
    aimee_cli_bin: Path = DEFAULT_AIMEE_CLI_BIN,
    aimee_embedded_bin: Path = DEFAULT_AIMEE_EMBEDDED_BIN,
    aimee_native_bin: Path = DEFAULT_AIMEE_NATIVE_BIN,
    aimee_embedded_installer: Path = DEFAULT_AIMEE_EMBEDDED_INSTALLER,
    embedded_socket_path: Path = DEFAULT_AIMEE_EMBEDDED_SOCKET,
    mtls_override: dict[str, Any] | None = None,
    aims_memory_bundle_dir: Path = Path("/opt/aimee/memory"),
    aims_memory_runtime_dir: Path = Path("/opt/aims-memory/server"),
    trusted_proxy_secret_path: Path = Path("/etc/smoothllm/aimee-proxy.secret"),
) -> dict[str, Any]:
    """Return full status for SmoothGUI /aimee page without exposing secrets."""
    profile_dir = Path(str(enrollment.get("profile_dir") or DEFAULT_AIMEE_PROFILE_DIR))
    mtls = mtls_override if isinstance(mtls_override, dict) else verify_mtls_profile_dir(profile_dir)
    embedded_uds = verify_embedded_uds_socket(embedded_socket_path)
    server_state = _probe_systemd_active(AIMEE_SERVER_UNIT)
    mem_bundle = (aims_memory_bundle_dir / "provision/prepare.py").is_file()
    mem_provisioned = (aims_memory_runtime_dir / "bin/launch-resource").is_file()
    sso_configured = trusted_proxy_secret_path.is_file() and not trusted_proxy_secret_path.is_symlink()
    mode = str(enrollment.get("mode") or "local").strip()
    local_uds_ready = bool(embedded_uds["ready"])
    if mode == "remote" and mtls["enrolled"]:
        transport = "mtls"
    elif local_uds_ready:
        transport = "unix"
    elif mtls["enrolled"]:
        transport = "mtls"
    else:
        transport = "unconfigured"
    authority_ready = local_uds_ready or bool(mtls["enrolled"])
    return {
        "schema_version": 1,
        "transport": transport,
        "cli": {
            "installed": aimee_cli_bin.is_file(),
            "binary_path": str(aimee_cli_bin),
            "version": _probe_binary_version(aimee_cli_bin),
        },
        "embedded_binary": {
            "installed": aimee_embedded_bin.is_file(),
            "binary_path": str(aimee_embedded_bin),
            "version": _probe_binary_version(aimee_embedded_bin),
        },
        "native_launcher": {
            "installed": aimee_native_bin.is_file(),
            "binary_path": str(aimee_native_bin),
            "version": _probe_binary_version(aimee_native_bin),
        },
        "embedded_installer": {
            "installed": aimee_embedded_installer.is_file(),
            "binary_path": str(aimee_embedded_installer),
        },
        "embedded_uds": embedded_uds,
        "local_server": {
            "unit": AIMEE_SERVER_UNIT,
            "active_state": server_state,
            "active": server_state == "active",
            "deployment_profile": "embedded",
            "embedded_socket": str(embedded_socket_path),
            "mtls_port": 8743,
            "web_port": DEFAULT_AIMEE_WEB_PORT,
            "web_base_path": DEFAULT_AIMEE_WEB_BASE_PATH,
            "web_url_path": f"{DEFAULT_AIMEE_WEB_BASE_PATH}/dashboard",
        },
        "aims_memory": {
            "bundle_installed": mem_bundle,
            "provisioned": mem_provisioned,
            "native_memory_ready": mem_provisioned and server_state == "active",
        },
        "trusted_proxy_sso": {
            "configured": sso_configured,
            "secret_file": str(trusted_proxy_secret_path),
            "user_header": "X-Aimee-Forwarded-User",
        },
        "enrollment": enrollment,
        "mtls_profile": mtls,
        "fail_closed_warning": (
            None
            if authority_ready
            else "Neither local aimee-embedded UDS (/var/lib/aimee/aimee-http.sock) nor an Aimee mTLS profile is ready; aimee-native bridges will fail closed with HTTP 503."
        ),
        "supported_models": [m.to_dict() for m in SUPPORTED_AIMEE_MODELS],
    }


def default_aimee_native_port(upstream_port: int) -> int:
    """Return canonical aimee-native listen port: 8001 for standard port 8000, else upstream_port + 100."""
    return DEFAULT_AIMEE_NATIVE_PORT if upstream_port == DEFAULT_INFERENCE_PORT else upstream_port + 100


def build_aimee_native_bridge_spec(
    *,
    deployment_id: str,
    engine_id: str,
    adapter_id: str,
    upstream_port: int,
    policy: AimeeNativePolicy,
    aimee_native_bin: Path = DEFAULT_AIMEE_NATIVE_BIN,
    slot_save_dir: Path | None = None,
    embedded_socket: Path = DEFAULT_AIMEE_EMBEDDED_SOCKET,
) -> dict[str, Any]:
    """Render safe argv and systemd binding for smoothllm-aimee-native@<id>.service."""
    if adapter_id not in SUPPORTED_MODELS_BY_ID:
        raise ValueError(f"unsupported aimee-native adapter_id {adapter_id!r}")

    listen_port = policy.listen_port if policy.listen_port is not None else default_aimee_native_port(upstream_port)
    listen_host = _validate_listen_host(policy.listen_host)
    listen_addr = f"[{listen_host}]:{listen_port}" if ":" in listen_host else f"{listen_host}:{listen_port}"
    probe_host = "127.0.0.1" if listen_host in ("0.0.0.0", "::", "localhost") else listen_host
    probe_url_host = f"[{probe_host}]" if ":" in probe_host else probe_host
    upstream_url = f"http://127.0.0.1:{upstream_port}"

    if engine_id == "radiance":
        subcommand = "serve-radiance"
        engine_args = ["--radiance-url", upstream_url]
    elif engine_id == "smoothinfer":
        subcommand = "serve-smoothinfer"
        engine_args = ["--smoothinfer-url", upstream_url]
    elif engine_id == "llamacpp":
        subcommand = "serve-llamacpp"
        sdir = slot_save_dir or (DEFAULT_AIMEE_SLOTS_ROOT / deployment_id)
        engine_args = [
            "--llamacpp-url",
            upstream_url,
            "--slot-id",
            "0",
            "--slot-save-dir",
            str(sdir),
        ]
    else:
        raise ValueError(f"unsupported engine_id {engine_id!r} for aimee-native bridge")

    argv = [
        str(aimee_native_bin),
        subcommand,
        "--model",
        adapter_id,
        "--listen",
        listen_addr,
        "--store",
        policy.store,
        "--limit-tokens",
        str(policy.limit_tokens),
        "--native-budget-tokens",
        str(policy.native_budget_tokens),
        *engine_args,
    ]
    if policy.native_tools:
        argv.append("--native-tools")
    if policy.ingest_conversations:
        argv.append("--ingest-conversations")

    return {
        "enabled": True,
        "adapter_id": adapter_id,
        "three_slot_banks": engine_id == "smoothinfer",
        "ingest_conversations": policy.ingest_conversations,
        "systemd_unit": f"smoothllm-aimee-native@{deployment_id}.service",
        "binds_to": f"smoothllm-deploy@{deployment_id}.service",
        "after": [f"smoothllm-deploy@{deployment_id}.service"],
        "stop_before_engine": True,
        "listen_url": f"http://{probe_url_host}:{listen_port}",
        "health_url": f"http://{probe_url_host}:{listen_port}/health",
        "profile_dir": policy.profile_dir,
        "embedded_socket": str(embedded_socket),
        "local_transport": "unix",
        "argv": argv,
        "env": {
            "AIMEE_HOME": str(embedded_socket.parent),
            "AIMEE_EMBEDDED_SOCKET": str(embedded_socket),
            "AIMEE_CLIENT_PROFILE_DIR": policy.profile_dir,
            "AIMEE_NATIVE_INGEST_CONVERSATIONS": "1" if policy.ingest_conversations else "0",
        },
        "policy": policy.to_dict(),
    }
