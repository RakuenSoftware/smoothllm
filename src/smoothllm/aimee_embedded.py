"""Auto-configuration and supervision for Embedded Aimee paired with smooth-radiance.

Discovers the local smooth-radiance endpoint and active model(s) from either the
live OpenAI-compatible /v1/models endpoint or /etc/smoothllm/radiance.yaml, then
idempotently configures Embedded Aimee ($AIMEE_HOME/aimee.yaml, provider state,
and /etc/default/smoothllm-aimee-server) without clobbering operator overrides
such as AIMEE_UPSTREAM_URL.
"""

from __future__ import annotations

import argparse
import grp
import json
import os
import pwd
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smoothllm.radiance import DEFAULT_RADIANCE_CONFIG_PATH, parse_radiance_yaml_all_models

DEFAULT_AIMEE_HOME = Path("/var/lib/aimee")
DEFAULT_AIMEE_ENV_FILE = Path("/etc/default/smoothllm-aimee-server")
DEFAULT_AIMEE_SPA_PATH = Path("/usr/share/smoothllm/aimee-runtime-web/index.html")
DEFAULT_AIMEE_MODULES_DIR = Path("/usr/libexec/aimee-modules")
DEFAULT_AIMEE_PROXY_SECRET_PATH = Path("/etc/smoothllm/aimee-proxy.secret")
DEFAULT_AIMEE_NGINX_PROXY_SECRET_CONF = Path("/etc/smoothllm/nginx-aimee-proxy-secret.conf")
DEFAULT_AIMEE_PROXY_USER_HEADER = "X-Aimee-Forwarded-User"
DEFAULT_AIMEE_PROXY_ADMIN_USER = "admin"
DEFAULT_RADIANCE_PORT = 8000
DEFAULT_AIMEE_WEB_PORT = 8444
DEFAULT_AIMEE_WEB_BASE_PATH = "/aimee-app"


@dataclass(frozen=True)
class RadianceEndpointInfo:
    host: str
    port: int
    base_url: str
    default_model: str
    models: tuple[str, ...]
    source: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": "smooth-radiance",
            "host": self.host,
            "port": self.port,
            "base_url": self.base_url,
            "default_model": self.default_model,
            "models": list(self.models),
            "source": self.source,
        }


def _probe_live_models(base_url: str, *, timeout: float = 2.0) -> list[str]:
    url = f"{base_url.rstrip('/')}/models"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return []
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, ValueError):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    models: list[str] = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
            models.append(item["id"].strip())
    return models


def discover_smooth_radiance(
    *,
    radiance_config_path: Path = DEFAULT_RADIANCE_CONFIG_PATH,
    probe_live: bool = True,
    timeout: float = 2.0,
) -> RadianceEndpointInfo:
    """Discover local smooth-radiance port and model list."""
    port = DEFAULT_RADIANCE_PORT
    yaml_models: list[str] = []
    if radiance_config_path.is_file():
        raw = radiance_config_path.read_text(encoding="utf-8", errors="replace")
        parsed = parse_radiance_yaml_all_models(raw)
        srv = parsed.get("server") or {}
        raw_port = srv.get("port")
        if raw_port is not None:
            try:
                p = int(str(raw_port).strip())
                if 1 <= p <= 65535:
                    port = p
            except ValueError:
                pass
        models_map = parsed.get("models") or {}
        if isinstance(models_map, dict):
            yaml_models = [str(k).strip() for k in models_map.keys() if str(k).strip()]

    base_url = f"http://127.0.0.1:{port}/v1"
    live_models = _probe_live_models(base_url, timeout=timeout) if probe_live else []
    if live_models:
        models = tuple(live_models)
        source = "live_v1_models"
    elif yaml_models:
        models = tuple(yaml_models)
        source = "radiance_yaml"
    else:
        models = ("default",)
        source = "default_fallback"

    return RadianceEndpointInfo(
        host="127.0.0.1",
        port=port,
        base_url=base_url,
        default_model=models[0],
        models=models,
        source=source,
    )


def render_embedded_aimee_yaml(endpoint: RadianceEndpointInfo) -> str:
    """Render minimal valid Aimee server YAML for embedded deployment.

    Deployment profile is controlled by AIMEE_DEPLOYMENT_PROFILE=embedded and
    model/provider wiring lives in $AIMEE_HOME/models.json (not aimee.yaml).
    """
    del endpoint
    return (
        "# Auto-configured by smoothllm-aimee-configure (embedded deployment profile)\n"
        "aimee:\n"
        "  api:\n"
        "    http_port: 8740\n"
        "    tls_port: 8743\n"
        "    mtls: optional\n"
        "    rate_limit_per_min: 0\n"
        '    remote_writes: "off"\n'
        "ensemble:\n"
        "  enabled: false\n"
    )


DEFAULT_EMBEDDED_MODEL_TIMEOUT_MS = 900000
_EMBEDDED_MODEL_ROLES = [
    "code",
    "explain",
    "refactor",
    "draft",
    "execute",
    "summarize",
    "format",
    "reason",
    "search",
    "all",
]


def sync_embedded_models_json(models_path: Path, endpoint: RadianceEndpointInfo) -> bool:
    """Idempotently register local smooth-radiance in $AIMEE_HOME/models.json.

    Preserves any operator-added models, providers, and non-empty default_agent.
    """
    if models_path.is_symlink():
        raise ValueError(f"refusing to write models.json through symlink: {models_path}")

    doc: dict[str, Any] = {}
    if models_path.is_file():
        try:
            loaded = json.loads(models_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                doc = loaded
        except ValueError:
            doc = {}

    providers = doc.get("providers")
    if not isinstance(providers, list):
        providers = []
    models = doc.get("models")
    if not isinstance(models, list):
        models = []

    managed_provider = {
        "name": "smooth-radiance",
        "provider": "openai",
        "endpoint": endpoint.base_url,
        "auth_type": "none",
    }
    updated_provider = False
    for idx, item in enumerate(providers):
        if isinstance(item, dict) and item.get("name") == "smooth-radiance":
            providers[idx] = {**item, **managed_provider}
            updated_provider = True
            break
    if not updated_provider:
        providers.append(managed_provider)

    managed_model_defaults: dict[str, Any] = {
        "name": "smooth-radiance",
        "registration": "smooth-radiance",
        "provider": "openai",
        "auth_type": "none",
        "endpoint": endpoint.base_url,
        "model": endpoint.default_model,
        "enabled": True,
        "tools_enabled": True,
        "max_tokens": 8192,
        "max_turns": -1,
        "max_parallel": 3,
        "timeout_ms": DEFAULT_EMBEDDED_MODEL_TIMEOUT_MS,
        "roles": list(_EMBEDDED_MODEL_ROLES),
    }
    updated_model = False
    for idx, item in enumerate(models):
        if isinstance(item, dict) and item.get("name") == "smooth-radiance":
            merged = {**managed_model_defaults, **item}
            merged["endpoint"] = endpoint.base_url
            merged["model"] = endpoint.default_model
            merged["provider"] = "openai"
            merged["auth_type"] = "none"
            merged["registration"] = "smooth-radiance"
            models[idx] = merged
            updated_model = True
            break
    if not updated_model:
        models.append(managed_model_defaults)

    if not doc.get("default_agent"):
        doc["default_agent"] = "smooth-radiance"
    doc["providers"] = providers
    doc["models"] = models

    rendered = json.dumps(doc, indent=2) + "\n"
    existing = models_path.read_text(encoding="utf-8", errors="replace") if models_path.is_file() else ""
    if existing == rendered:
        return False

    models_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".models-json-", dir=str(models_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, models_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return True


def merge_env_file(existing_text: str, updates: dict[str, str]) -> str:
    """Merge managed key=value pairs into an EnvironmentFile while preserving operator overrides."""
    lines = existing_text.splitlines() if existing_text else []
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out.append(line)
            continue
        key, _ = stripped.split("=", 1)
        key = key.strip()
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            out.append(line)
    for key, val in updates.items():
        if key not in seen:
            out.append(f"{key}={val}")
    return "\n".join(out) + "\n"


def _atomic_write_secret(path: Path, content: str, mode: int = 0o640, group_name: str = "www-data") -> None:
    if path.is_symlink():
        raise ValueError(f"refusing to write secret through symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".aimee-secret-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        if os.geteuid() == 0:
            try:
                gid = grp.getgrnam(group_name).gr_gid
                os.chown(tmp_name, 0, gid)
            except (KeyError, OSError):
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def ensure_trusted_proxy_secret(
    secret_path: Path = DEFAULT_AIMEE_PROXY_SECRET_PATH,
    nginx_conf_path: Path = DEFAULT_AIMEE_NGINX_PROXY_SECRET_CONF,
) -> dict[str, Any]:
    """Ensure the host-only loopback reverse-proxy shared secret exists (never stored in SQLite)."""
    if secret_path.is_symlink():
        raise ValueError(f"trusted proxy secret path must not be a symlink: {secret_path}")
    created = False
    secret = ""
    if secret_path.is_file():
        secret = secret_path.read_text(encoding="utf-8", errors="replace").strip()
    if len(secret) < 32:
        secret = secrets.token_hex(32)
        _atomic_write_secret(secret_path, secret + "\n", mode=0o640)
        created = True
    else:
        try:
            os.chmod(secret_path, 0o640)
        except OSError:
            pass

    expected_nginx = f'proxy_set_header X-Aimee-Proxy-Secret "{secret}";\n'
    existing_nginx = (
        nginx_conf_path.read_text(encoding="utf-8", errors="replace")
        if nginx_conf_path.is_file() and not nginx_conf_path.is_symlink()
        else ""
    )
    if existing_nginx != expected_nginx:
        _atomic_write_secret(nginx_conf_path, expected_nginx, mode=0o640)
        created = True

    if created and os.geteuid() == 0 and shutil.which("systemctl"):
        try:
            probe = subprocess.run(
                ["systemctl", "is-active", "--quiet", "nginx"],
                check=False,
                timeout=5,
            )
            if probe.returncode == 0:
                subprocess.run(["systemctl", "reload", "nginx"], check=False, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass

    return {
        "secret_file": str(secret_path),
        "nginx_conf": str(nginx_conf_path),
        "created": created,
    }


def configure_embedded_aimee(
    *,
    aimee_home: Path = DEFAULT_AIMEE_HOME,
    env_file: Path = DEFAULT_AIMEE_ENV_FILE,
    radiance_config_path: Path = DEFAULT_RADIANCE_CONFIG_PATH,
    proxy_secret_path: Path = DEFAULT_AIMEE_PROXY_SECRET_PATH,
    nginx_proxy_conf_path: Path = DEFAULT_AIMEE_NGINX_PROXY_SECRET_CONF,
    probe_live: bool = True,
    apply: bool = False,
    overwrite_yaml: bool = False,
) -> dict[str, Any]:
    """Discover smooth-radiance and generate/apply embedded Aimee configuration."""
    endpoint = discover_smooth_radiance(
        radiance_config_path=radiance_config_path,
        probe_live=probe_live,
    )
    yaml_path = aimee_home / "aimee.yaml"
    models_json_path = aimee_home / "models.json"
    provider_json_path = aimee_home / "smoothllm-provider.json"
    rendered_yaml = render_embedded_aimee_yaml(endpoint)

    existing_env = env_file.read_text(encoding="utf-8", errors="replace") if env_file.is_file() else ""
    has_embedder = any(
        line.strip().startswith("EMBEDDER_URL=") and line.strip().split("=", 1)[1].strip()
        for line in existing_env.splitlines()
    )
    managed_env = {
        "AIMEE_DEPLOYMENT_PROFILE": "embedded",
        "AIMEE_HOME": str(aimee_home),
        "AIMEE_WEB_BIND": f"127.0.0.1:{DEFAULT_AIMEE_WEB_PORT}",
        "AIMEE_WEB_NO_TLS": "1",
        "AIMEE_WEB_BASE_PATH": DEFAULT_AIMEE_WEB_BASE_PATH,
        "AIMEE_WEB_TRUSTED_PROXY_SECRET_FILE": str(proxy_secret_path),
        "AIMEE_WEB_TRUSTED_PROXY_USER_HEADER": DEFAULT_AIMEE_PROXY_USER_HEADER,
        "AIMEE_WEB_TRUSTED_PROXY_ADMIN_USER": DEFAULT_AIMEE_PROXY_ADMIN_USER,
        "AIMEE_MEMORY_PROVISION": "on",
        "AIMEE_MEMORY_TYPED_FACTS": "on" if has_embedder else "off",
        "AIMEE_RESOURCE_BINARY": "/usr/bin/aimee-server",
        "AIMEE_MODULE_MANIFEST": "/opt/aimee/module-grants/embedded.modules",
        "AIMEE_MODULE_GRANT_SRC": "/opt/aimee/module-grants/embedded",
        "AIMEE_DEFAULT_PROVIDER": "smooth-radiance",
        "AIMEE_LOCAL_LLM_URL": endpoint.base_url,
        "AIMEE_LOCAL_LLM_MODEL": endpoint.default_model,
        "SYNTHESIS_ENDPOINT": f"http://{endpoint.host}:{endpoint.port}",
        "SYNTHESIS_MODEL": endpoint.default_model,
    }
    merged_env = merge_env_file(existing_env, managed_env)

    provider_doc = {
        "schema_version": 1,
        "deployment_profile": "embedded",
        "web_bind": f"127.0.0.1:{DEFAULT_AIMEE_WEB_PORT}",
        "web_base_path": DEFAULT_AIMEE_WEB_BASE_PATH,
        "trusted_proxy_secret_file": str(proxy_secret_path),
        "trusted_proxy_user_header": DEFAULT_AIMEE_PROXY_USER_HEADER,
        "memory_provision": "on",
        "radiance": endpoint.to_dict(),
    }

    yaml_written = False
    models_written = False
    proxy_secret_info: dict[str, Any] = {
        "secret_file": str(proxy_secret_path),
        "nginx_conf": str(nginx_proxy_conf_path),
        "created": False,
    }
    if apply:
        aimee_home.mkdir(parents=True, exist_ok=True)
        env_file.parent.mkdir(parents=True, exist_ok=True)
        proxy_secret_info = ensure_trusted_proxy_secret(
            secret_path=proxy_secret_path,
            nginx_conf_path=nginx_proxy_conf_path,
        )
        should_write_yaml = overwrite_yaml or not yaml_path.is_file() or (
            "Auto-configured by smoothllm-aimee-configure" in yaml_path.read_text(encoding="utf-8", errors="replace")
        )
        if should_write_yaml:
            yaml_path.write_text(rendered_yaml, encoding="utf-8")
            yaml_written = True
        models_written = sync_embedded_models_json(models_json_path, endpoint)
        provider_json_path.write_text(json.dumps(provider_doc, indent=2) + "\n", encoding="utf-8")
        env_file.write_text(merged_env, encoding="utf-8")
        try:
            pw = pwd.getpwnam("aimee")
            os.chown(aimee_home, pw.pw_uid, pw.pw_gid)
            os.chmod(aimee_home, 0o700)
            for p in (yaml_path, models_json_path, provider_json_path):
                if p.is_file():
                    os.chown(p, pw.pw_uid, pw.pw_gid)
                    os.chmod(p, 0o600)
            aims_root = Path("/opt/aims-memory")
            if os.geteuid() == 0:
                aims_root.mkdir(parents=True, exist_ok=True)
                os.chown(aims_root, 0, 0)
                os.chmod(aims_root, 0o755)
        except (KeyError, PermissionError, OSError):
            pass
        _ensure_local_postgres_vault_credentials(aimee_home)

    return {
        "ok": True,
        "applied": apply,
        "yaml_written": yaml_written,
        "models_written": models_written,
        "aimee_home": str(aimee_home),
        "aimee_yaml": str(yaml_path),
        "models_json": str(models_json_path),
        "provider_json": str(provider_json_path),
        "env_file": str(env_file),
        "trusted_proxy": proxy_secret_info,
        "radiance": endpoint.to_dict(),
    }


def _vault_has_postgres_credential(server_bin: Path, aimee_home: Path, op_byte: bytes) -> bool:
    """Return True if Vault already holds the requested postgres DSN (op 2=runtime, 3=migration)."""
    if not server_bin.is_file():
        return False
    cmd = [str(server_bin), "--postgres-vault-resource"]
    if os.geteuid() == 0 and Path("/usr/sbin/runuser").is_file():
        try:
            pwd.getpwnam("aimee")
            cmd = ["/usr/sbin/runuser", "-u", "aimee", "--", *cmd]
        except KeyError:
            pass
    env = {"AIMEE_HOME": str(aimee_home), "PATH": "/usr/local/bin:/usr/bin:/bin"}
    try:
        res = subprocess.run(
            cmd,
            input=op_byte,
            env=env,
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0 and len(res.stdout.strip()) > 0


def _ensure_local_postgres_vault_credentials(
    aimee_home: Path,
    *,
    server_bin: Path | None = None,
) -> bool:
    """Ensure local PostgreSQL has distinct runtime/migrator roles sealed into Aimee's Vault.

    Aimee's postgres module requires AIMEE_STORE_URL (runtime role) and
    AIMEE_STORE_MIGRATION_URL (distinct schema-owner role) targeting the same
    database. Passwords are generated on first boot, applied to local PostgreSQL,
    and sealed directly into Vault via `aimee-server --bootstrap-vault-env`
    without ever writing plaintext credentials to disk.
    """
    if os.geteuid() != 0 or not Path("/usr/bin/psql").is_file():
        return False
    if server_bin is None:
        for candidate in (Path("/usr/bin/aimee-server"), Path("/usr/local/bin/aimee-server")):
            if candidate.is_file():
                server_bin = candidate
                break
    if server_bin is None or not server_bin.is_file():
        return False

    # Check if both credentials are already sealed in Vault.
    if _vault_has_postgres_credential(server_bin, aimee_home, b"\x02") and _vault_has_postgres_credential(
        server_bin, aimee_home, b"\x03"
    ):
        return False

    # Verify local PostgreSQL is reachable before mutating roles or Vault.
    try:
        probe = subprocess.run(
            ["su", "-", "postgres", "-c", "psql -tAc 'SELECT 1'"],
            capture_output=True,
            check=False,
            timeout=10,
        )
        if probe.returncode != 0:
            return False
    except (OSError, subprocess.TimeoutExpired):
        return False

    runtime_pass = secrets.token_hex(24)
    migrator_pass = secrets.token_hex(24)
    # Create/update distinct schema-owner (aimee_store_migrator) and runtime (aimee)
    # roles on local database `aimee` via psql stdin so passwords never appear in argv.
    sql_script = f"""\
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aimee_store_migrator') THEN
        CREATE ROLE aimee_store_migrator LOGIN PASSWORD '{migrator_pass}';
    ELSE
        ALTER ROLE aimee_store_migrator WITH LOGIN PASSWORD '{migrator_pass}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aimee') THEN
        CREATE ROLE aimee LOGIN PASSWORD '{runtime_pass}';
    ELSE
        ALTER ROLE aimee WITH LOGIN PASSWORD '{runtime_pass}';
    END IF;
END
$$;
"""
    try:
        res_roles = subprocess.run(
            ["su", "-", "postgres", "-c", "psql -v ON_ERROR_STOP=1"],
            input=sql_script.encode("utf-8"),
            capture_output=True,
            check=False,
            timeout=15,
        )
        if res_roles.returncode != 0:
            return False
        subprocess.run(
            [
                "su",
                "-",
                "postgres",
                "-c",
                "psql -tAc \"SELECT 1 FROM pg_database WHERE datname='aimee'\" | grep -q 1 "
                "|| createdb -O aimee_store_migrator aimee",
            ],
            capture_output=True,
            check=False,
            timeout=15,
        )
        grants_sql = """\
ALTER DATABASE aimee OWNER TO aimee_store_migrator;
ALTER SCHEMA public OWNER TO aimee_store_migrator;
GRANT CONNECT ON DATABASE aimee TO aimee;
GRANT USAGE ON SCHEMA public TO aimee;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO aimee;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO aimee;
ALTER DEFAULT PRIVILEGES FOR ROLE aimee_store_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO aimee;
ALTER DEFAULT PRIVILEGES FOR ROLE aimee_store_migrator IN SCHEMA public
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO aimee;
"""
        res_grants = subprocess.run(
            ["su", "-", "postgres", "-c", "psql -d aimee -v ON_ERROR_STOP=1"],
            input=grants_sql.encode("utf-8"),
            capture_output=True,
            check=False,
            timeout=15,
        )
        if res_grants.returncode != 0:
            return False
    except (OSError, subprocess.TimeoutExpired):
        return False

    runtime_dsn = f"postgresql://aimee:{runtime_pass}@127.0.0.1:5432/aimee?sslmode=disable"
    migrator_dsn = f"postgresql://aimee_store_migrator:{migrator_pass}@127.0.0.1:5432/aimee?sslmode=disable"
    vault_env = dict(os.environ)
    vault_env["HOME"] = str(aimee_home)
    vault_env["AIMEE_HOME"] = str(aimee_home)
    vault_env["AIMEE_STORE_URL"] = runtime_dsn
    vault_env["AIMEE_STORE_MIGRATION_URL"] = migrator_dsn
    try:
        res_vault = subprocess.run(
            [str(server_bin), "--bootstrap-vault-env", "--drop-user", "aimee"],
            env=vault_env,
            capture_output=True,
            check=False,
            timeout=15,
        )
        return res_vault.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _ensure_local_postgres_db() -> None:
    """Best-effort creation of local PostgreSQL 'aimee' role and database when postgres is local."""
    _ensure_local_postgres_vault_credentials(DEFAULT_AIMEE_HOME)


def configure_cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="smoothllm-aimee-configure",
        description="Auto-configure Embedded Aimee to use local smooth-radiance.",
    )
    parser.add_argument("--aimee-home", type=Path, default=DEFAULT_AIMEE_HOME)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_AIMEE_ENV_FILE)
    parser.add_argument("--radiance-config", type=Path, default=DEFAULT_RADIANCE_CONFIG_PATH)
    parser.add_argument("--no-probe", action="store_true", help="Skip live HTTP probe of /v1/models")
    parser.add_argument("--apply", action="store_true", help="Write configuration files to disk")
    parser.add_argument("--overwrite-yaml", action="store_true", help="Overwrite customized aimee.yaml")
    args = parser.parse_args(argv)

    result = configure_embedded_aimee(
        aimee_home=args.aimee_home,
        env_file=args.env_file,
        radiance_config_path=args.radiance_config,
        probe_live=not args.no_probe,
        apply=args.apply,
        overwrite_yaml=args.overwrite_yaml,
    )
    print(json.dumps(result, indent=2))
    return 0


def _bootstrap_instance_identity(aimee_home: Path, modules_dir: Path, env: dict[str, str]) -> None:
    """Idempotently initialize the signed first-boot server identity latch as user 'aimee'."""
    mod_server = modules_dir / "aimee-module-server"
    if not mod_server.is_file():
        return
    local_link = Path("/usr/local/libexec/aimee-modules")
    try:
        if modules_dir.is_dir():
            local_link.parent.mkdir(parents=True, exist_ok=True)
            if local_link.is_symlink() and local_link.resolve() != modules_dir.resolve():
                local_link.unlink()
            if not local_link.exists():
                local_link.symlink_to(modules_dir)
    except OSError:
        pass
    cmd = [str(mod_server), "__aimee_instance_bootstrap", str(aimee_home)]
    if os.geteuid() == 0 and Path("/usr/sbin/runuser").is_file():
        try:
            pwd.getpwnam("aimee")
            cmd = ["/usr/sbin/runuser", "-u", "aimee", "--", *cmd]
        except KeyError:
            pass
    try:
        subprocess.run(cmd, env=env, check=False, capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        pass


def entrypoint_main(argv: list[str] | None = None) -> int:
    """Supervise embedded aimee-server + aimee-runtime-web with smooth-radiance auto-config."""
    del argv
    aimee_home = Path(os.environ.get("AIMEE_HOME", str(DEFAULT_AIMEE_HOME)))
    configure_embedded_aimee(aimee_home=aimee_home, apply=True)
    _ensure_local_postgres_db()

    server_bin = Path(os.environ.get("AIMEE_SERVER_BIN", "/usr/bin/aimee-server"))
    web_bin = Path(os.environ.get("AIMEE_RUNTIME_WEB_BIN", "/usr/bin/aimee-runtime-web"))
    spa_path = Path(os.environ.get("AIMEE_SPA_PATH", str(DEFAULT_AIMEE_SPA_PATH)))
    modules_dir = Path(os.environ.get("AIMEE_MODULES_DIR", str(DEFAULT_AIMEE_MODULES_DIR)))
    web_bind = os.environ.get("AIMEE_WEB_BIND", f"127.0.0.1:{DEFAULT_AIMEE_WEB_PORT}")
    web_port = web_bind.rsplit(":", 1)[-1] if ":" in web_bind else str(DEFAULT_AIMEE_WEB_PORT)
    sock_path = aimee_home / "aimee.sock"

    child_env = dict(os.environ)
    child_env.setdefault("HOME", str(aimee_home))
    child_env.setdefault("AIMEE_DEPLOYMENT_PROFILE", "embedded")
    child_env.setdefault("AIMEE_INSTANCE_ROLE", "server")
    child_env.setdefault("AIMEE_HOME", str(aimee_home))
    child_env.setdefault("AIMEE_MODULES_DIR", str(modules_dir))
    mod_server = modules_dir / "aimee-module-server"
    if mod_server.is_file():
        child_env.setdefault("AIMEE_MODULE_RUNTIME_BIN", str(mod_server))
    aimee_lib_dir = Path("/usr/lib/smoothllm/aimee")
    if aimee_lib_dir.is_dir():
        prev_ld = child_env.get("LD_LIBRARY_PATH", "")
        if str(aimee_lib_dir) not in prev_ld.split(":"):
            child_env["LD_LIBRARY_PATH"] = f"{aimee_lib_dir}:{prev_ld}" if prev_ld else str(aimee_lib_dir)
    child_env.setdefault("AIMEE_WEB_BIND", web_bind)
    child_env.setdefault("AIMEE_WEB_NO_TLS", "1")
    child_env.setdefault("AIMEE_WEB_BASE_PATH", DEFAULT_AIMEE_WEB_BASE_PATH)

    if not server_bin.is_file():
        print(f"aimee-embedded-entrypoint: {server_bin} not found", file=sys.stderr)
        return 127

    _bootstrap_instance_identity(aimee_home, modules_dir, child_env)

    procs: list[subprocess.Popen[bytes]] = []
    stopping = False

    def _handle_sig(signum: int, _frame: Any) -> None:
        nonlocal stopping
        stopping = True
        for p in procs:
            if p.poll() is None:
                p.terminate()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    srv_cmd = [str(server_bin), "--foreground", f"--socket={sock_path}"]
    if os.geteuid() == 0 and Path("/usr/sbin/runuser").is_file():
        try:
            pwd.getpwnam("aimee")
            srv_cmd = ["/usr/sbin/runuser", "-u", "aimee", "--", *srv_cmd]
        except KeyError:
            pass
    srv_proc = subprocess.Popen(srv_cmd, env=child_env)
    procs.append(srv_proc)

    if web_bin.is_file():
        web_cmd = [
            str(web_bin),
            "-port",
            str(web_port),
            "-socket",
            str(sock_path),
            "-db",
            str(aimee_home / "webchat.db"),
        ]
        if spa_path.is_file():
            web_cmd.extend(["-spa", str(spa_path)])
        web_proc = subprocess.Popen(web_cmd, env=child_env)
        procs.append(web_proc)

    exit_code = 0
    try:
        while not stopping:
            for p in procs:
                rc = p.poll()
                if rc is not None:
                    exit_code = rc
                    stopping = True
                    break
            time.sleep(0.5)
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(configure_cli_main())
