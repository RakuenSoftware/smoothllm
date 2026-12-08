"""CLI entry point for smoothllm-admin HTTP service."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from smoothllm import __version__
from smoothllm.admin_api import AdminConfig, create_server
from smoothllm.profiles import DEFAULT_PROFILE_DIRS


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-admin",
        description="Local-only SmoothLLM administration and diagnostics HTTP API.",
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
        help="Allow POST /api/v1/profiles/select (read-only by default)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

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
