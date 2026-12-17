"""CLI entry point for smoothllm-gateway (dedicated OpenAI-compatible inference gateway)."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from smoothllm import __version__
from smoothllm.gateway import (
    DEFAULT_GATEWAY_HOST,
    DEFAULT_GATEWAY_PORT,
    DEFAULT_MAX_CONCURRENT,
    DEFAULT_MAX_QUEUE,
    DEFAULT_QUEUE_TIMEOUT_S,
    DEFAULT_UPSTREAM_TIMEOUT_S,
    GatewayConfig,
    create_gateway_server,
)
from smoothllm.state import DEFAULT_STATE_DB_PATH


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-gateway",
        description="Dedicated streaming OpenAI-compatible inference gateway for SmoothLLM.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--host", default=DEFAULT_GATEWAY_HOST, help=f"Bind address (default: {DEFAULT_GATEWAY_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_GATEWAY_PORT, help=f"Bind port (default: {DEFAULT_GATEWAY_PORT})")
    parser.add_argument(
        "--state-db",
        default=str(DEFAULT_STATE_DB_PATH),
        help="SQLite WAL state database path (default: /var/lib/smoothllm/state.db)",
    )
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("SMOOTHLLM_GATEWAY_TOKEN") or os.environ.get("SMOOTHLLM_ADMIN_TOKEN"),
        help="Optional static Bearer token in addition to SQLite API tokens",
    )
    parser.add_argument(
        "--allow-unauthenticated",
        action="store_true",
        help="Disable Bearer auth (loopback development/testing only)",
    )
    parser.add_argument("--max-concurrent", type=int, default=DEFAULT_MAX_CONCURRENT, help="Max concurrent upstream requests")
    parser.add_argument("--max-queue", type=int, default=DEFAULT_MAX_QUEUE, help="Max queued requests before HTTP 429")
    parser.add_argument("--queue-timeout", type=float, default=DEFAULT_QUEUE_TIMEOUT_S, help="Queue wait timeout in seconds")
    parser.add_argument("--upstream-timeout", type=float, default=DEFAULT_UPSTREAM_TIMEOUT_S, help="Upstream read timeout in seconds")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = GatewayConfig(
        host=args.host,
        port=args.port,
        state_db_path=Path(args.state_db),
        auth_token=args.auth_token,
        allow_unauthenticated=args.allow_unauthenticated,
        max_concurrent=args.max_concurrent,
        max_queue=args.max_queue,
        queue_timeout_s=args.queue_timeout,
        upstream_timeout_s=args.upstream_timeout,
    )
    server = create_gateway_server(cfg)

    def _stop(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    print(
        f"smoothllm-gateway {__version__} listening on http://{cfg.host}:{cfg.port} "
        f"(max_concurrent={cfg.max_concurrent}, max_queue={cfg.max_queue})",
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
