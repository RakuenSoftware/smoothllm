import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from smoothllm.diag_cli import main
from smoothllm.inventory import discover_inventory


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(value), encoding="utf-8")

    def pci(self, bdf, **attrs):
        for name, value in attrs.items():
            self.write(f"sys/bus/pci/devices/{bdf}/{name}", value)

    def kfd(self, node, gpu_id, domain, location, target):
        base = f"sys/class/kfd/kfd/topology/nodes/{node}"
        self.write(f"{base}/gpu_id", gpu_id)
        self.write(f"{base}/properties", f"domain {domain}\nlocation_id {location}\ngfx_target_version {target}\n")

    def test_mixed_amd_devices_use_pci_domain_and_location_not_node_order(self):
        self.pci("0001:03:00.0", **{"class": "0x030000"}, vendor="0x1002",
                 device="0x744c", numa_node=0, mem_info_vram_total=24 * 2**30,
                 mem_info_vram_used=2**30)
        self.pci("0000:03:00.0", **{"class": "0x120000"}, vendor="0x1002",
                 mem_info_vram_total=32 * 2**30, mem_info_vram_used=0)
        self.kfd(0, 0, 0, 0x300, 110000)  # CPU node must not contribute.
        self.kfd(1, 123, 1, 0x300, 110000)
        self.kfd(2, 456, 0, 0x300, 90006)
        self.write("proc/meminfo", "MemTotal: 1048576 kB\nMemAvailable: 524288 kB\n")

        snapshot = discover_inventory(self.root)
        mi50, xtx = snapshot.devices
        self.assertEqual((mi50.device_id, mi50.arch), ("0000:03:00.0", "gfx906"))
        self.assertEqual(mi50.free_vram_bytes, 32 * 2**30)
        self.assertEqual((xtx.device_id, xtx.arch), ("0001:03:00.0", "gfx1100"))
        self.assertEqual(xtx.free_vram_bytes, 23 * 2**30)
        self.assertEqual(xtx.numa_node, 0)
        self.assertEqual(snapshot.total_ram_bytes, 2**30)
        self.assertEqual(snapshot.available_ram_bytes, 2**29)

    def test_missing_and_inconsistent_telemetry_stays_unknown(self):
        self.pci("0000:01:00.0", **{"class": "0x030200"}, vendor="0x10de", numa_node=-1)
        self.pci("0000:02:00.0", **{"class": "0x030000"}, vendor="0x8086", device="0xA780",
                 mem_info_vram_total=2, mem_info_vram_used=1)
        self.pci("0000:03:00.0", **{"class": "0x030000"}, vendor="0x8086", device="0xffff")
        self.pci("0000:04:00.0", **{"class": "0x030000"}, vendor="0x1002",
                 mem_info_vram_total=2, mem_info_vram_used=3)
        self.pci("0000:02:00.1", **{"class": "0x040300"}, vendor="0x8086")  # Audio.
        self.write("proc/meminfo", "MemTotal: 1024 kB\n")

        snapshot = discover_inventory(self.root)
        nvidia, intel, unknown_intel, amd = snapshot.devices
        self.assertEqual(nvidia.vendor, "nvidia")
        self.assertIsNone(nvidia.arch)
        self.assertIsNone(nvidia.numa_node)
        self.assertIsNone(nvidia.total_vram_bytes)
        self.assertEqual(intel.vendor, "intel")
        self.assertEqual(intel.arch, "rpl-s")
        self.assertIsNone(intel.total_vram_bytes)
        self.assertIsNone(intel.free_vram_bytes)
        self.assertIsNone(unknown_intel.arch)
        self.assertIsNone(amd.free_vram_bytes)
        self.assertIsNone(snapshot.available_ram_bytes)

    def test_conflicting_kfd_architectures_stay_unknown(self):
        self.pci("0000:03:00.0", **{"class": "0x030000"}, vendor="0x1002")
        self.kfd(1, 123, 0, 0x300, 110000)
        self.kfd(2, 456, 0, 0x300, 90006)
        self.assertIsNone(discover_inventory(self.root).devices[0].arch)

    @patch("smoothllm.inventory.subprocess.run")
    def test_nvidia_matches_pci_address_and_uses_reported_free_memory(self, run):
        from smoothllm.inventory import _nvidia_telemetry

        run.return_value.stdout = (
            "00000001:03:00.0, GPU-12345678-1234-1234-1234-123456789abc, 12.0, 16384, 100, 16000\n"
            "00000000:05:00.0, N/A, N/A, 4096, N/A, N/A\n"
            "invalid, GPU-12345678-1234-1234-1234-123456789abc, 8.0, 4096, 0, 4096\n"
            "0000:06:00.0, GPU-1111, 8.0, 4096, 0, 4096\n"
            "00000000:06:00.0, GPU-2222, 8.0, 4096, 0, 4096\n"
        )
        telemetry = _nvidia_telemetry()
        gpu = telemetry["0001:03:00.0"]
        self.assertEqual(gpu["arch"], "sm_120")
        self.assertEqual(gpu["compute_capability"], (12, 0))
        self.assertEqual(gpu["uuid"], "GPU-12345678-1234-1234-1234-123456789abc")
        self.assertEqual(gpu["free_vram_bytes"], 16000 * 2**20)
        self.assertIsNone(telemetry["0000:05:00.0"]["free_vram_bytes"])
        self.assertNotIn("0000:06:00.0", telemetry)
        self.assertNotIn("invalid", telemetry)
        self.assertEqual(run.call_args.kwargs["timeout"], 3)

    @patch("smoothllm.inventory.subprocess.run")
    def test_live_inventory_only_merges_nvml_rows_for_matching_nvidia_devices(self, run):
        self.pci("0000:03:00.0", **{"class": "0x030000"}, vendor="0x10de")
        self.pci("0000:04:00.0", **{"class": "0x030000"}, vendor="0x1002")
        run.return_value.stdout = (
            "00000000:04:00.0, N/A, 8.0, 2048, 0, 2048\n"
            "00000000:03:00.0, N/A, 12.0, 16384, 100, 16000\n"
            "00000000:05:00.0, N/A, 8.0, 2048, 0, 2048\n"
        )
        # Redirect reads under the live root without touching host sysfs.
        original_glob = Path.glob

        def fixture_glob(path, pattern):
            return original_glob(self.root / path.relative_to("/"), pattern)

        with patch.object(Path, "glob", fixture_glob), patch("smoothllm.inventory.parse_meminfo", return_value={}):
            nvidia, amd = discover_inventory().devices
        self.assertEqual(nvidia.arch, "sm_120")
        self.assertEqual(nvidia.free_vram_bytes, 16000 * 2**20)
        self.assertIsNone(amd.arch)
        self.assertIsNone(amd.free_vram_bytes)
        run.assert_called_once()

    @patch("smoothllm.inventory.subprocess.run", side_effect=subprocess.TimeoutExpired("nvidia-smi", 3))
    def test_nvidia_probe_timeout_is_nonfatal(self, run):
        from smoothllm.inventory import _nvidia_telemetry

        self.assertEqual(_nvidia_telemetry(), {})

    @patch("smoothllm.inventory.subprocess.run")
    def test_fixture_root_never_executes_nvidia_smi(self, run):
        self.pci("0000:03:00.0", **{"class": "0x030000"}, vendor="0x10de")
        gpu = discover_inventory(self.root).devices[0]
        self.assertIsNone(gpu.compute_capability)
        run.assert_not_called()

    def test_cli_prints_json_on_host_without_devices(self):
        output = io.StringIO()
        snapshot = discover_inventory(self.root)
        with patch("smoothllm.diag_cli.discover_inventory", return_value=snapshot), redirect_stdout(output):
            self.assertEqual(main(["inventory"]), 0)
        self.assertEqual(json.loads(output.getvalue()), {
            "total_ram_bytes": None, "available_ram_bytes": None, "devices": [],
        })
