"""CLI entry point for smoothllm-wake (MagicPacket sender & transparent wake-on-demand proxy)."""

from __future__ import annotations

import argparse
import json
import shlex
import signal
import subprocess
import sys

from smoothllm import __version__
from smoothllm.wake import (
    WakeProxyConfig,
    create_wake_proxy,
    send_magic_packet,
    wait_for_tcp_ready,
)


def _parse_host_port(spec: str) -> tuple[str, int]:
    if ":" not in spec:
        raise ValueError(f"Expected host:port, got {spec!r}")
    host, port_s = spec.rsplit(":", 1)
    return host, int(port_s)


def _cmd_send(args: argparse.Namespace) -> int:
    try:
        sent = send_magic_packet(
            mac=args.mac,
            broadcast=args.broadcast,
            port=args.port,
            count=args.count,
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    payload: dict[str, object] = {
        "mac": args.mac,
        "broadcast": args.broadcast,
        "port": args.port,
        "packets_sent": sent,
    }

    if args.wait:
        try:
            host, port = _parse_host_port(args.wait)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        ready, elapsed = wait_for_tcp_ready(host, port, timeout_s=args.timeout)
        payload["target"] = args.wait
        payload["ready"] = ready
        payload["elapsed_s"] = elapsed
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            if ready:
                print(f"Sent {sent} WoL packet(s) to {args.mac}; {args.wait} ready in {elapsed}s")
            else:
                print(f"Sent {sent} WoL packet(s) to {args.mac}; timed out waiting for {args.wait} ({elapsed}s)")
        return 0 if ready else 1

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Sent {sent} WoL MagicPacket(s) to {args.mac} via {args.broadcast}:{args.port}")
    return 0


def _cmd_proxy(args: argparse.Namespace) -> int:
    try:
        listen_host, listen_port = _parse_host_port(args.listen)
        target_host, target_port = _parse_host_port(args.target)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    wake_fn = None
    if args.wake_cmd:
        wake_cmd = shlex.split(args.wake_cmd)

        def _custom_wake() -> None:
            send_magic_packet(mac=args.mac, broadcast=args.broadcast, port=args.wol_port)
            subprocess.run(wake_cmd, check=False)

        wake_fn = _custom_wake

    cfg = WakeProxyConfig(
        listen_host=listen_host,
        listen_port=listen_port,
        target_host=target_host,
        target_port=target_port,
        mac=args.mac,
        broadcast=args.broadcast,
        wol_port=args.wol_port,
        wake_timeout_s=args.wake_timeout,
        wake_fn=wake_fn,
    )
    server = create_wake_proxy(cfg)

    def _stop(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)

    print(
        f"smoothllm-wake proxy {__version__} listening on {listen_host}:{listen_port} -> "
        f"{target_host}:{target_port} (MAC {args.mac}, wake_timeout={args.wake_timeout}s)",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-wake",
        description="Send Wake-on-LAN MagicPackets or run a transparent wake-on-demand TCP proxy.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_send = sub.add_parser("send", help="Send a WoL MagicPacket and optionally wait for TCP readiness")
    p_send.add_argument("mac", help="Target NIC MAC address (e.g. aa:bb:cc:dd:ee:ff)")
    p_send.add_argument("--broadcast", default="255.255.255.255", help="Broadcast address")
    p_send.add_argument("--port", type=int, default=9, help="UDP port (default: 9)")
    p_send.add_argument("--count", type=int, default=3, help="Number of MagicPackets to send (default: 3)")
    p_send.add_argument("--wait", help="Optional host:port to poll until awake (e.g. 192.168.1.50:8080)")
    p_send.add_argument("--timeout", type=float, default=90.0, help="Wait timeout in seconds (default: 90)")
    p_send.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_send.set_defaults(func=_cmd_send)

    p_proxy = sub.add_parser(
        "proxy",
        help="Run a transparent TCP wake-on-demand proxy on an always-on LAN node",
    )
    p_proxy.add_argument("--listen", default="0.0.0.0:8080", help="Listen host:port (default: 0.0.0.0:8080)")
    p_proxy.add_argument("--target", required=True, help="Target SmoothLLM host:port (e.g. 192.168.1.50:8080)")
    p_proxy.add_argument("--mac", required=True, help="Target SmoothLLM NIC MAC address")
    p_proxy.add_argument("--broadcast", default="255.255.255.255", help="Broadcast address")
    p_proxy.add_argument("--wol-port", type=int, default=9, help="WoL UDP port (default: 9)")
    p_proxy.add_argument("--wake-timeout", type=float, default=90.0, help="Seconds to wait for wake (default: 90)")
    p_proxy.add_argument("--wake-cmd", help="Optional extra wake command (e.g. IPMI or qm wakeup) run alongside WoL")
    p_proxy.set_defaults(func=_cmd_proxy)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
