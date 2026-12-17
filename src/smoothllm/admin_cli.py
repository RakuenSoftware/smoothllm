"""CLI entry point for smoothllm-admin HTTP service."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from smoothllm import __version__
from smoothllm.admin_api import AdminConfig, create_server
from smoothllm.auth import DEFAULT_SESSION_IDLE_SECONDS, AuthManager
from smoothllm.hostctl import DEFAULT_HOSTCTL_SOCKET
from smoothllm.models import DEFAULT_ARTIFACTS_ROOT, DEFAULT_MODELS_ROOT
from smoothllm.profiles import DEFAULT_PROFILE_DIRS
from smoothllm.state import DEFAULT_STATE_DB_PATH, StateStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-admin",
        description="Local-only SmoothLLM administration, diagnostics, and managed inference HTTP API.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8420, help="Bind port (default: 8420)")
    parser.add_argument(
        "--tuples-dir",
        default="/usr/share/smoothllm/tuples",
        help="Directory containing SmoothLLM tuple JSON manifests",
    )
    parser.add_argument(
        "--benchmarks-dir",
        default="/var/lib/smoothllm/benchmarks",
        help="Directory containing exported benchmark JSON results",
    )
    parser.add_argument(
        "--state-db",
        default=str(DEFAULT_STATE_DB_PATH),
        help="SQLite WAL state database path (default: /var/lib/smoothllm/state.db)",
    )
    parser.add_argument(
        "--models-root",
        default=str(DEFAULT_MODELS_ROOT),
        help="Managed model library directory (default: /var/lib/smoothllm/models)",
    )
    parser.add_argument(
        "--artifacts-root",
        default=str(DEFAULT_ARTIFACTS_ROOT),
        help="Derived engine artifact cache directory (default: /var/lib/smoothllm/artifacts)",
    )
    parser.add_argument(
        "--hostctl-socket",
        default=str(DEFAULT_HOSTCTL_SOCKET),
        help="smoothllm-hostctl UNIX socket path (default: /run/smoothllm/hostctl.sock)",
    )
    parser.add_argument(
        "--session-idle-timeout",
        type=int,
        default=DEFAULT_SESSION_IDLE_SECONDS,
        help="Browser session idle timeout in seconds (default: 1800)",
    )
    parser.add_argument(
        "--schedule-poll-interval",
        type=float,
        default=30.0,
        help="Background schedule/queue reconciliation interval in seconds (0 disables; default: 30)",
    )
    parser.add_argument(
        "--profile-dir",
        help="Optional override directory for SmoothLLM TuneD profiles",
    )
    parser.add_argument(
        "--ui-dir",
        help="Optional directory of static UI assets to serve at /",
    )
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("SMOOTHLLM_ADMIN_TOKEN"),
        help="Optional bearer token (or set SMOOTHLLM_ADMIN_TOKEN)",
    )
    parser.add_argument(
        "--allow-mutations",
        action="store_true",
        help="Allow mutating API operations (read-only by default)",
    )
    parser.add_argument(
        "--create-user",
        metavar="USERNAME",
        help="Create or update a SmoothGUI login user in state.db and exit (reads password from --password-env or stdin)",
    )
    parser.add_argument(
        "--password-env",
        metavar="ENV_VAR",
        help="Environment variable containing the password for --create-user (never logged)",
    )
    parser.add_argument(
        "--user-role",
        default="admin",
        choices=("admin", "operator"),
        help="Role for --create-user (default: admin)",
    )
    parser.add_argument(
        "--must-change-password",
        action="store_true",
        help="Require password rotation on first SmoothGUI login for --create-user",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.create_user:
        if args.password_env:
            password = os.environ.get(args.password_env, "")
        else:
            password = sys.stdin.readline().rstrip("\r\n")
        store = StateStore(Path(args.state_db))
        auth = AuthManager(store, idle_timeout_seconds=args.session_idle_timeout)
        user = auth.create_or_update_user(
            args.create_user,
            password,
            role=args.user_role,
            must_change_password=args.must_change_password,
        )
        store.record_audit_event(
            actor="cli",
            source="cli",
            action="auth.user.upsert",
            target_id=user["username"],
            detail={"role": user["role"], "must_change_password": user["must_change_password"]},
        )
        print(f"Updated SmoothLLM user '{user['username']}' (role={user['role']})")
        return 0

    profile_dirs = (Path(args.profile_dir),) if args.profile_dir else DEFAULT_PROFILE_DIRS
    config = AdminConfig(
        host=args.host,
        port=args.port,
        tuples_dir=Path(args.tuples_dir),
        benchmarks_dir=Path(args.benchmarks_dir),
        profile_dirs=profile_dirs,
        ui_dir=Path(args.ui_dir) if args.ui_dir else None,
        auth_token=args.auth_token,
        allow_mutations=args.allow_mutations,
        state_db_path=Path(args.state_db),
        models_root=Path(args.models_root),
        artifacts_root=Path(args.artifacts_root),
        hostctl_socket_path=Path(args.hostctl_socket),
        session_idle_timeout_s=args.session_idle_timeout,
        schedule_poll_interval_s=args.schedule_poll_interval,
    )
    server = create_server(config)

    def _shutdown(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _shutdown)

    print(
        f"smoothllm-admin {__version__} listening on http://{config.host}:{config.port} "
        f"(mutations={'enabled' if config.allow_mutations else 'disabled'})",
        file=sys.stderr,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
