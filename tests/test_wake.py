"""Unit and integration tests for WoL MagicPacket builder and wake-on-demand TCP proxy."""

from __future__ import annotations

import socket
import threading
import time
import unittest
from unittest import mock

from smoothllm.wake import WakeProxyConfig, build_magic_packet, create_wake_proxy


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
        finally:
            proxy.server_close()


if __name__ == "__main__":
    unittest.main()
