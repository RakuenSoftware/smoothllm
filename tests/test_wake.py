"""Unit and integration tests for WoL MagicPacket builder and wake-on-demand TCP proxy."""

from __future__ import annotations

import socket
import threading
import time
import unittest
from unittest import mock

from smoothllm.wake import (
    WakeProxyConfig,
    _configure_stream_socket,
    build_magic_packet,
    create_wake_proxy,
)


class TestWakeOnLAN(unittest.TestCase):
    def test_build_magic_packet_format_and_validation(self) -> None:
        pkt = build_magic_packet("aa:bb:cc:dd:ee:ff")
        self.assertEqual(len(pkt), 102)
        self.assertEqual(pkt[:6], b"\xff" * 6)
        self.assertEqual(pkt[6:], bytes.fromhex("aabbccddeeff") * 16)

        pkt_dash = build_magic_packet("AA-BB-CC-DD-EE-FF")
        self.assertEqual(pkt_dash, pkt)

        with self.assertRaises(ValueError):
            build_magic_packet("not-a-mac")

    def test_wake_on_demand_proxy_wakes_sleeping_target_and_relays_traffic(self) -> None:
        # Reserve an ephemeral port for the "sleeping" target server, then close it
        probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe_sock.bind(("127.0.0.1", 0))
        target_port = probe_sock.getsockname()[1]
        probe_sock.close()

        target_started = threading.Event()
        target_stop = threading.Event()

        def _start_delayed_echo_server() -> None:
            def _serve() -> None:
                time.sleep(0.08)  # Simulate host waking up
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
                    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    srv.bind(("127.0.0.1", target_port))
                    srv.listen(5)
                    srv.settimeout(0.5)
                    target_started.set()
                    while not target_stop.is_set():
                        try:
                            conn, _ = srv.accept()
                        except TimeoutError:
                            continue
                        with conn:
                            data = conn.recv(1024)
                            if data:
                                conn.sendall(b"AWAKE:" + data)

            threading.Thread(target=_serve, daemon=True).start()

        cfg = WakeProxyConfig(
            listen_host="127.0.0.1",
            listen_port=0,
            target_host="127.0.0.1",
            target_port=target_port,
            mac="aa:bb:cc:dd:ee:ff",
            connect_timeout_s=0.2,
            wake_timeout_s=5.0,
            poll_interval_s=0.05,
            wake_fn=_start_delayed_echo_server,
        )
        proxy = create_wake_proxy(cfg)
        proxy_port = proxy.server_address[1]
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()

        try:
            with socket.create_connection(("127.0.0.1", proxy_port), timeout=5.0) as client:
                client.sendall(b"ping-llm")
                client.shutdown(socket.SHUT_WR)
                reply = client.recv(1024)
            self.assertEqual(reply, b"AWAKE:ping-llm")
            self.assertEqual(proxy.wake_count, 1)
            self.assertTrue(target_started.is_set())
        finally:
            target_stop.set()
            proxy.shutdown()
            proxy.server_close()
            proxy_thread.join(timeout=2)

    def test_wake_proxy_avoids_double_connect_timeout_before_wol(self) -> None:
        defaults = WakeProxyConfig()
        self.assertLessEqual(defaults.connect_timeout_s, 0.5)
        self.assertLessEqual(defaults.poll_interval_s, 0.25)
        self.assertGreaterEqual(defaults.stream_timeout_s or 0.0, 900.0)

        connect_attempts = 0
        woke = False
        fake_sock = mock.Mock(spec=socket.socket)

        def fake_create_connection(_addr: tuple[str, int], timeout: float = 1.0) -> socket.socket:
            nonlocal connect_attempts
            connect_attempts += 1
            if not woke:
                raise TimeoutError("host asleep")
            return fake_sock

        def fake_wake() -> None:
            nonlocal woke
            # Exactly one initial probe should have failed before WoL fires (no double timeout)
            self.assertEqual(connect_attempts, 1)
            woke = True

        cfg = WakeProxyConfig(
            listen_host="127.0.0.1",
            listen_port=0,
            target_host="192.0.2.1",
            target_port=8000,
            mac="aa:bb:cc:dd:ee:ff",
            connect_timeout_s=0.35,
            wake_timeout_s=5.0,
            poll_interval_s=0.05,
            wake_fn=fake_wake,
        )
        proxy = create_wake_proxy(cfg)
        try:
            with mock.patch("smoothllm.wake.socket.create_connection", side_effect=fake_create_connection):
                sock = proxy.ensure_target_connected()
            self.assertIs(sock, fake_sock)
            self.assertEqual(proxy.wake_count, 1)
            self.assertEqual(connect_attempts, 2)
            fake_sock.settimeout.assert_called_with(cfg.stream_timeout_s)
        finally:
            proxy.server_close()

    def test_wake_proxy_preserves_delayed_first_byte_and_chunk_gaps(self) -> None:
        """A short connect_timeout_s must not cut off slow first bytes or gaps between chunks."""
        stop_event = threading.Event()
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind(("127.0.0.1", 0))
        target_port = server_sock.getsockname()[1]
        server_sock.listen(5)
        server_sock.settimeout(0.2)

        def _serve() -> None:
            while not stop_event.is_set():
                try:
                    conn, _ = server_sock.accept()
                except TimeoutError:
                    continue
                with conn:
                    req = conn.recv(64)
                    if req == b"slow-first":
                        time.sleep(0.25)
                        conn.sendall(b"FIRST_OK")
                    elif req == b"gapped":
                        conn.sendall(b"A")
                        time.sleep(0.25)
                        conn.sendall(b"B")

        srv_thread = threading.Thread(target=_serve, daemon=True)
        srv_thread.start()

        cfg = WakeProxyConfig(
            listen_host="127.0.0.1",
            listen_port=0,
            target_host="127.0.0.1",
            target_port=target_port,
            connect_timeout_s=0.1,
            stream_timeout_s=2.0,
        )
        proxy = create_wake_proxy(cfg)
        proxy_port = proxy.server_address[1]
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()

        def _recv_all(sock: socket.socket) -> bytes:
            chunks: list[bytes] = []
            while True:
                data = sock.recv(1024)
                if not data:
                    break
                chunks.append(data)
            return b"".join(chunks)

        try:
            with socket.create_connection(("127.0.0.1", proxy_port), timeout=3.0) as client:
                client.sendall(b"slow-first")
                client.shutdown(socket.SHUT_WR)
                self.assertEqual(_recv_all(client), b"FIRST_OK")

            with socket.create_connection(("127.0.0.1", proxy_port), timeout=3.0) as client:
                client.sendall(b"gapped")
                client.shutdown(socket.SHUT_WR)
                self.assertEqual(_recv_all(client), b"AB")
        finally:
            stop_event.set()
            proxy.shutdown()
            proxy.server_close()
            server_sock.close()
            proxy_thread.join(timeout=2)
            srv_thread.join(timeout=2)

    def test_wake_proxy_cleans_up_stalled_target_and_disconnected_client(self) -> None:
        """Stalled targets must hit stream_timeout_s and release worker threads cleanly."""
        stop_event = threading.Event()
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind(("127.0.0.1", 0))
        target_port = server_sock.getsockname()[1]
        server_sock.listen(5)
        server_sock.settimeout(0.2)

        def _serve() -> None:
            while not stop_event.is_set():
                try:
                    conn, _ = server_sock.accept()
                except TimeoutError:
                    continue
                with conn:
                    req = conn.recv(64)
                    if req == b"stall":
                        # Never send anything; wait until stop_event
                        stop_event.wait(timeout=2.0)
                    elif req == b"stream":
                        for _ in range(50):
                            if stop_event.is_set():
                                break
                            try:
                                conn.sendall(b"x" * 1024)
                                time.sleep(0.01)
                            except OSError:
                                break

        srv_thread = threading.Thread(target=_serve, daemon=True)
        srv_thread.start()

        cfg = WakeProxyConfig(
            listen_host="127.0.0.1",
            listen_port=0,
            target_host="127.0.0.1",
            target_port=target_port,
            connect_timeout_s=0.1,
            stream_timeout_s=0.2,
        )
        proxy = create_wake_proxy(cfg)
        proxy_port = proxy.server_address[1]
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()

        try:
            baseline_threads = threading.active_count()

            # 1. Stalled target should EOF after ~stream_timeout_s rather than hanging forever
            t0 = time.monotonic()
            with socket.create_connection(("127.0.0.1", proxy_port), timeout=2.0) as client:
                client.sendall(b"stall")
                client.shutdown(socket.SHUT_WR)
                data = client.recv(1024)
            elapsed = time.monotonic() - t0
            self.assertEqual(data, b"")
            self.assertLess(elapsed, 1.0)

            # 2. Disconnected client during streaming should tear down proxy workers promptly
            client2 = socket.create_connection(("127.0.0.1", proxy_port), timeout=2.0)
            client2.sendall(b"stream")
            _ = client2.recv(64)
            client2.close()

            # Wait briefly for proxy worker threads to exit
            deadline = time.monotonic() + 1.0
            while threading.active_count() > baseline_threads and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertLessEqual(threading.active_count(), baseline_threads)
        finally:
            stop_event.set()
            proxy.shutdown()
            proxy.server_close()
            server_sock.close()
            proxy_thread.join(timeout=2)
            srv_thread.join(timeout=2)

    def test_wake_proxy_concurrent_burst_does_not_serialize_retries(self) -> None:
        """Eight simultaneous callers should send one wake packet and not serialize retries."""
        n_callers = 8
        barrier = threading.Barrier(n_callers)
        lock = threading.Lock()
        initial_attempts = 0
        poll_attempts = 0
        woke_event = threading.Event()

        def fake_create_connection(_addr: tuple[str, int], timeout: float = 1.0) -> socket.socket:
            nonlocal initial_attempts
            # First attempt per caller fails after connect_timeout_s
            barrier.wait(timeout=2.0)
            with lock:
                initial_attempts += 1
            time.sleep(0.1)
            raise OSError("host asleep")

        def fake_wait_and_connect(*_args: object, **_kwargs: object) -> socket.socket:
            nonlocal poll_attempts
            with lock:
                poll_attempts += 1
            woke_event.wait(timeout=1.0)
            return mock.Mock(spec=socket.socket)

        def fake_wake() -> None:
            woke_event.set()

        cfg = WakeProxyConfig(
            listen_host="127.0.0.1",
            listen_port=0,
            target_host="192.0.2.1",
            target_port=8000,
            connect_timeout_s=0.1,
            stream_timeout_s=120.0,
            wake_timeout_s=5.0,
            poll_interval_s=0.05,
            wake_fn=fake_wake,
        )
        proxy = create_wake_proxy(cfg)
        errors: list[Exception] = []

        def _caller() -> None:
            try:
                sock = proxy.ensure_target_connected()
                sock.settimeout.assert_called_with(120.0)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        try:
            with (
                mock.patch("smoothllm.wake.socket.create_connection", side_effect=fake_create_connection),
                mock.patch("smoothllm.wake._wait_and_connect_tcp", side_effect=fake_wait_and_connect),
            ):
                t0 = time.monotonic()
                threads = [threading.Thread(target=_caller) for _ in range(n_callers)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=3.0)
                elapsed = time.monotonic() - t0

            self.assertEqual(errors, [])
            self.assertEqual(proxy.wake_count, 1)
            self.assertEqual(initial_attempts, n_callers)
            self.assertEqual(poll_attempts, n_callers)
            # If retries serialized under _wake_lock, 8 * 0.1s = 0.8s; parallel should be ~0.1s
            self.assertLess(elapsed, 0.35)
        finally:
            proxy.server_close()

    def test_wake_proxy_allows_long_unidirectional_stream_without_client_half_close(self) -> None:
        """An HTTP/1.1 client that stays open without SHUT_WR must not abort an active stream."""
        stop_event = threading.Event()
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind(("127.0.0.1", 0))
        target_port = server_sock.getsockname()[1]
        server_sock.listen(5)
        server_sock.settimeout(0.2)

        def _serve() -> None:
            while not stop_event.is_set():
                try:
                    conn, _ = server_sock.accept()
                except TimeoutError:
                    continue
                with conn:
                    req = conn.recv(64)
                    if req == b"long-stream":
                        # Stream for ~0.55s > stream_timeout_s (0.2s) while client stays silent.
                        for idx in range(11):
                            time.sleep(0.05)
                            conn.sendall(f"chunk-{idx}\n".encode())

        srv_thread = threading.Thread(target=_serve, daemon=True)
        srv_thread.start()

        cfg = WakeProxyConfig(
            listen_host="127.0.0.1",
            listen_port=0,
            target_host="127.0.0.1",
            target_port=target_port,
            connect_timeout_s=0.1,
            stream_timeout_s=0.2,
        )
        proxy = create_wake_proxy(cfg)
        proxy_port = proxy.server_address[1]
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()

        try:
            with socket.create_connection(("127.0.0.1", proxy_port), timeout=3.0) as client:
                # Deliberately DO NOT call client.shutdown(SHUT_WR) — matches HTTP/1.1 clients.
                client.sendall(b"long-stream")
                chunks: list[bytes] = []
                while True:
                    data = client.recv(1024)
                    if not data:
                        break
                    chunks.append(data)
            expected = "".join(f"chunk-{i}\n" for i in range(11)).encode()
            self.assertEqual(b"".join(chunks), expected)
        finally:
            stop_event.set()
            proxy.shutdown()
            proxy.server_close()
            server_sock.close()
            proxy_thread.join(timeout=2)
            srv_thread.join(timeout=2)


    def test_configure_stream_socket_sets_tcp_nodelay_and_keepalive(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as cli:
                peer, _ = srv.accept()
                with peer:
                    _configure_stream_socket(cli, 42.0)
                    self.assertEqual(cli.gettimeout(), 42.0)
                    self.assertEqual(cli.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 1)
                    self.assertNotEqual(cli.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
