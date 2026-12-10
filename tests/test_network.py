"""Unit tests for physical Ethernet network inspection and systemd-networkd configuration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smoothllm.network import (
    configure_interface,
    inspect_network,
    parse_static_network_file,
    render_static_network_file,
    static_network_path,
)


def _make_mock_nic(root: Path, name: str, mac: str, operstate: str = "up", speed: str = "10000") -> None:
    iface = root / "sys/class/net" / name
    (iface / "device").mkdir(parents=True)
    (iface / "address").write_text(f"{mac}\n", encoding="utf-8")
    (iface / "operstate").write_text(f"{operstate}\n", encoding="utf-8")
    (iface / "carrier").write_text("1\n" if operstate == "up" else "0\n", encoding="utf-8")
    (iface / "speed").write_text(f"{speed}\n", encoding="utf-8")
    (iface / "duplex").write_text("full\n", encoding="utf-8")


class TestNetwork(unittest.TestCase):
    def test_render_and_parse_static_network_roundtrip(self) -> None:
        rendered = render_static_network_file(
            interface="net1",
            address="192.168.1.252/23",
            gateway="192.168.1.1",
            dns=["192.168.1.1", "1.1.1.1"],
            metric=100,
        )
        self.assertIn("Name=net1", rendered)
        self.assertIn("Address=192.168.1.252/23", rendered)
        self.assertIn("Metric=100", rendered)

        parsed = parse_static_network_file(rendered)
        self.assertEqual(parsed["address"], "192.168.1.252/23")
        self.assertEqual(parsed["gateway"], "192.168.1.1")
        self.assertEqual(parsed["dns"], ["192.168.1.1", "1.1.1.1"])
        self.assertEqual(parsed["metric"], 100)

    def test_inspect_network_filters_physical_ethernet_and_reads_static_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            netd = Path(tmp) / "networkd"
            netd.mkdir(parents=True)

            _make_mock_nic(root, "net1", "a8:a1:59:3f:08:41", operstate="up", speed="10000")
            _make_mock_nic(root, "net2", "a8:a1:59:3f:08:3f", operstate="up", speed="2500")
            # Loopback, virtual, and wireless should be skipped
            (root / "sys/class/net/lo").mkdir(parents=True)
            (root / "sys/class/net/docker0").mkdir(parents=True)
            _make_mock_nic(root, "wlan0", "00:11:22:33:44:55")
            (root / "sys/class/net/wlan0/wireless").mkdir()

            static_network_path("net1", networkd_dir=netd).write_text(
                render_static_network_file("net1", "192.168.1.252/23", "192.168.1.1", ["192.168.1.1"], 100),
                encoding="utf-8",
            )

            report = inspect_network(root=root, networkd_dir=netd)
            names = [i["interface"] for i in report["interfaces"]]
            self.assertEqual(names, ["net1", "net2"])

            net1 = report["interfaces"][0]
            self.assertEqual(net1["mode"], "static")
            self.assertEqual(net1["speed_mbps"], 10000)
            self.assertEqual(net1["static_config"]["address"], "192.168.1.252/23")

            net2 = report["interfaces"][1]
            self.assertEqual(net2["mode"], "dhcp")
            self.assertIsNone(net2["static_config"])

    def test_configure_interface_static_and_dhcp_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            netd = Path(tmp) / "networkd"
            netd.mkdir(parents=True)
            _make_mock_nic(root, "net1", "a8:a1:59:3f:08:41")

            # Validation failures
            with self.assertRaises(ValueError):
                configure_interface("net1", "static", address="192.168.1.252", root=root, networkd_dir=netd)
            with self.assertRaises(ValueError):
                configure_interface("net1", "static", address="999.1.1.1/24", root=root, networkd_dir=netd)
            with self.assertRaises(ValueError):
                configure_interface(
                    "net1", "static", address="192.168.1.252/23", gateway="fe80::1", root=root, networkd_dir=netd
                )
            with self.assertRaises(ValueError):
                configure_interface("missing0", "dhcp", root=root, networkd_dir=netd)

            # Dry-run static
            dry = configure_interface(
                "net1",
                "static",
                address="192.168.1.252/23",
                gateway="192.168.1.1",
                dns="192.168.1.1, 1.1.1.1",
                metric=100,
                dry_run=True,
                root=root,
                networkd_dir=netd,
            )
            self.assertTrue(dry["dry_run"])
            self.assertFalse(static_network_path("net1", networkd_dir=netd).exists())

            # Apply static (mock networkctl)
            with mock.patch("smoothllm.network._run_cmd", return_value=(0, "", "")) as run_mock:
                res = configure_interface(
                    "net1",
                    "static",
                    address="192.168.1.252/23",
                    gateway="192.168.1.1",
                    dns=["192.168.1.1"],
                    metric=100,
                    dry_run=False,
                    root=root,
                    networkd_dir=netd,
                )
            self.assertFalse(res["dry_run"])
            self.assertTrue(static_network_path("net1", networkd_dir=netd).is_file())
            self.assertEqual(run_mock.call_count, 2)

            # Switch back to DHCP removes file
            with mock.patch("smoothllm.network._run_cmd", return_value=(0, "", "")) as run_mock:
                res_dhcp = configure_interface(
                    "net1",
                    "dhcp",
                    dry_run=False,
                    root=root,
                    networkd_dir=netd,
                )
            self.assertTrue(res_dhcp["removed"])
            self.assertFalse(static_network_path("net1", networkd_dir=netd).exists())
            self.assertEqual(run_mock.call_count, 2)


if __name__ == "__main__":
    unittest.main()
