"""Wake-on-LAN MagicPacket sender and transparent TCP wake-on-demand proxy."""

from __future__ import annotations

import re
import socket
import socketserver
import threading
import time
from dataclasses import dataclass
from typing import Callable

MAC_RE = re.compile(r"^[0-9a-fA-F]{2}([:\-][0-9a-fA-F]{2}){5}$")


def parse_mac_bytes(mac: str) -> bytes:
    cleaned = mac.strip()
    if not MAC_RE.match(cleaned):
        raise ValueError(f"Invalid MAC address: {mac!r} (expected format aa:bb:cc:dd:ee:ff)")
    hex_str = cleaned.replace(":", "").replace("-", "")
    return bytes.fromhex(hex_str)


def build_magic_packet(mac: str) -> bytes:
    """Build a standard 102-byte Wake-on-LAN MagicPacket (6x 0xFF + 16x MAC)."""
    mac_bytes = parse_mac_bytes(mac)
    return (b"\xff" * 6) + (mac_bytes * 16)


def send_magic_packet(
    mac: str,
    broadcast: str = "255.255.255.255",
    port: int = 9,
    count: int = 3,
    interval_s: float = 0.02,
) -> int:
    """Send UDP broadcast WoL MagicPacket(s) and return number of packets sent."""
    packet = build_magic_packet(mac)
    sent = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for idx in range(max(1, count)):
            sock.sendto(packet, (broadcast, port))
            sent += 1
            if idx + 1 < count and interval_s > 0:
                time.sleep(interval_s)
    return sent


def wait_for_tcp_ready(
    host: str,
    port: int,
    timeout_s: float = 90.0,
    poll_interval_s: float = 0.25,
    connect_timeout_s: float = 0.5,
) -> tuple[bool, float]:
    """Poll TCP connect to host:port until reachable or timeout expires."""
    t0 = time.monotonic()
    deadline = t0 + timeout_s
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with socket.create_connection((host, port), timeout=min(connect_timeout_s, remaining)):
                return True, round(time.monotonic() - t0, 3)
        except OSError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval_s, remaining))
    return False, round(time.monotonic() - t0, 3)


def _wait_and_connect_tcp(
    host: str,
    port: int,
    timeout_s: float = 90.0,
    poll_interval_s: float = 0.25,
    connect_timeout_s: float = 0.5,
) -> socket.socket | None:
    """Poll TCP connect to host:port and return the live connected socket once reachable."""
    t0 = time.monotonic()
    deadline = t0 + timeout_s
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            return socket.create_connection((host, port), timeout=min(connect_timeout_s, remaining))
        except OSError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval_s, remaining))
    return None


def _configure_stream_socket(sock: socket.socket, timeout_s: float | None) -> socket.socket:
    """Apply streaming timeout, TCP_NODELAY, and SO_KEEPALIVE to eliminate Nagle SSE stalls."""
    sock.settimeout(timeout_s)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass
    return sock


def _pipe_socket(
    src: socket.socket,
    dst: socket.socket,
    last_activity: list[float] | None = None,
    idle_timeout_s: float | None = None,
    done_event: threading.Event | None = None,
) -> None:
    aborted = False
    if done_event is not None or (idle_timeout_s is not None and idle_timeout_s > 0):
        poll_s = min(0.25, idle_timeout_s) if (idle_timeout_s is not None and idle_timeout_s > 0) else 0.25
        try:
            src.settimeout(poll_s)
        except OSError:
            pass
    try:
        while True:
            try:
                data = src.recv(65536)
            except TimeoutError:
                if done_event is not None and done_event.is_set():
                    break
                if idle_timeout_s is None:
                    continue
                if last_activity is not None and (time.monotonic() - last_activity[0]) < idle_timeout_s:
                    continue
                aborted = True
                break
            if not data:
                break
            if last_activity is not None:
                last_activity[0] = time.monotonic()
            dst.sendall(data)
            if last_activity is not None:
                last_activity[0] = time.monotonic()
    except OSError:
        aborted = True
    finally:
        if aborted:
            for sock in (src, dst):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        else:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass


@dataclass
class WakeProxyConfig:
    listen_host: str = "127.0.0.1"
    listen_port: int = 8080
    target_host: str = "127.0.0.1"
    target_port: int = 8081
    mac: str = "00:00:00:00:00:00"
    broadcast: str = "255.255.255.255"
    wol_port: int = 9
    connect_timeout_s: float = 0.35
    stream_timeout_s: float | None = 900.0
    wake_timeout_s: float = 90.0
    poll_interval_s: float = 0.25
    wake_cooldown_s: float = 5.0
    wake_fn: Callable[[], None] | None = None


class WakeOnDemandServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, config: WakeProxyConfig):
        self.config = config
        self._wake_lock = threading.Lock()
        self._last_wake_ts = 0.0
        self.wake_count = 0
        super().__init__((config.listen_host, config.listen_port), _WakeProxyHandler)

    def ensure_target_connected(self) -> socket.socket:
        cfg = self.config
        try:
            sock = socket.create_connection(
                (cfg.target_host, cfg.target_port),
                timeout=cfg.connect_timeout_s,
            )
            return _configure_stream_socket(sock, cfg.stream_timeout_s)
        except OSError:
            pass

        # Target appears asleep/unreachable; single-flight wake decision under the
        # lock, keeping all network retries outside the lock so concurrent callers
        # do not serialize on connect timeouts.
        with self._wake_lock:
            now = time.monotonic()
            if (now - self._last_wake_ts) >= cfg.wake_cooldown_s:
                if cfg.wake_fn is not None:
                    cfg.wake_fn()
                else:
                    send_magic_packet(
                        mac=cfg.mac,
                        broadcast=cfg.broadcast,
                        port=cfg.wol_port,
                    )
                self._last_wake_ts = time.monotonic()
                self.wake_count += 1

        sock = _wait_and_connect_tcp(
            cfg.target_host,
            cfg.target_port,
            timeout_s=cfg.wake_timeout_s,
            poll_interval_s=cfg.poll_interval_s,
            connect_timeout_s=max(cfg.connect_timeout_s, 0.5),
        )
        if sock is None:
            raise TimeoutError(
                f"Target {cfg.target_host}:{cfg.target_port} did not wake within {cfg.wake_timeout_s}s"
            )
        return _configure_stream_socket(sock, cfg.stream_timeout_s)


class _WakeProxyHandler(socketserver.BaseRequestHandler):
    server: WakeOnDemandServer  # type: ignore[assignment]

    def handle(self) -> None:
        client_sock: socket.socket = self.request
        stream_timeout_s = self.server.config.stream_timeout_s
        client_sock.settimeout(stream_timeout_s)
        try:
            upstream = self.server.ensure_target_connected()
        except (OSError, TimeoutError):
            return
        last_activity = [time.monotonic()]
        done_event = threading.Event()
        try:
            t1 = threading.Thread(
                target=_pipe_socket,
                args=(client_sock, upstream, last_activity, stream_timeout_s, done_event),
                daemon=True,
            )
            t2 = threading.Thread(
                target=_pipe_socket,
                args=(upstream, client_sock, last_activity, stream_timeout_s, done_event),
                daemon=True,
            )
            t1.start()
            t2.start()
            t2.join()
            done_event.set()
            t1.join()
        finally:
            try:
                upstream.close()
            except OSError:
                pass


def create_wake_proxy(config: WakeProxyConfig) -> WakeOnDemandServer:
    return WakeOnDemandServer(config)
