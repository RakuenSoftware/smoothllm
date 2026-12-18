"""Unit tests for PCIe/NUMA/NVMe topology probes and binary ABI auditing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smoothllm.abi import analyze_compute_runtime_paths, audit_process_maps, parse_ldd_output
from smoothllm.topology import probe_topology


class TestTopology(unittest.TestCase):
    def test_probe_topology_detects_pcie_degradation_and_nvme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            node0 = root / "sys/devices/system/node/node0"
            node0.mkdir(parents=True)
            (node0 / "cpulist").write_text("0-15\n", encoding="utf-8")

            pci_dev = root / "sys/devices/pci0000:00/0000:43:00.0"
            pci_dev.mkdir(parents=True)
            (pci_dev / "vendor").write_text("0x1002\n", encoding="utf-8")
            (pci_dev / "device").write_text("0x744c\n", encoding="utf-8")
            (pci_dev / "current_link_speed").write_text("8.0 GT/s PCIe\n", encoding="utf-8")
            (pci_dev / "max_link_speed").write_text("16.0 GT/s PCIe\n", encoding="utf-8")
            (pci_dev / "current_link_width").write_text("8\n", encoding="utf-8")
            (pci_dev / "max_link_width").write_text("16\n", encoding="utf-8")
            (pci_dev / "numa_node").write_text("0\n", encoding="utf-8")

            card0 = root / "sys/class/drm/card0"
            card0.mkdir(parents=True)
            (card0 / "device").symlink_to(pci_dev)

            nvme0 = root / "sys/block/nvme0n1"
            (nvme0 / "device").mkdir(parents=True)
            (nvme0 / "queue").mkdir(parents=True)
            (nvme0 / "device/model").write_text("INTEL SSDPED1D480GA\n", encoding="utf-8")
            (nvme0 / "device/numa_node").write_text("0\n", encoding="utf-8")
            (nvme0 / "queue/scheduler").write_text("[none] mq-deadline kyber\n", encoding="utf-8")
            (nvme0 / "queue/read_ahead_kb").write_text("128\n", encoding="utf-8")

            topo = probe_topology(root=root)
            self.assertEqual(len(topo["gpus"]), 1)
            gpu = topo["gpus"][0]
            self.assertEqual(gpu["pci_slot"], "0000:43:00.0")
            self.assertEqual(gpu["local_cpulist"], "0-15")
            self.assertTrue(gpu["pcie_width_degraded"])
            self.assertTrue(gpu["pcie_speed_degraded"])

            self.assertEqual(len(topo["nvme_devices"]), 1)
            self.assertEqual(topo["nvme_devices"][0]["scheduler"], "none")
            self.assertEqual(topo["nvme_devices"][0]["read_ahead_kb"], 128)


class TestBinaryABI(unittest.TestCase):
    def test_detects_mixed_rocm_generations_and_missing_libs(self) -> None:
        ldd_out = (
            "\tlinux-vdso.so.1 (0x00007fff)\n"
            "\tlibamdhip64.so.7 => /opt/rocm/core-10.2/lib/libamdhip64.so.7 (0x00007f01)\n"
            "\tlibamdhip64.so.5 => /usr/lib/x86_64-linux-gnu/libamdhip64.so.5 (0x00007f02)\n"
            "\tlibmissing.so.1 => not found\n"
        )
        resolved, missing = parse_ldd_output(ldd_out)
        self.assertEqual(missing, ["libmissing.so.1"])
        analysis = analyze_compute_runtime_paths(resolved)
        self.assertEqual(analysis["rocm_generations"], ["amd-rocm-10.2", "debian-rocm-5.x"])
        self.assertTrue(any("mixed ROCm generations" in i for i in analysis["issues"]))

    def test_clean_rocm_10_2_passes(self) -> None:
        ldd_out = (
            "\tlibamdhip64.so.7 => /opt/rocm/core-10.2/lib/libamdhip64.so.7 (0x00007f01)\n"
            "\tlibrocblas.so.4 => /opt/rocm/core-10.2/lib/librocblas.so.4 (0x00007f02)\n"
            "\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f03)\n"
        )
        resolved, missing = parse_ldd_output(ldd_out)
        self.assertEqual(missing, [])
        analysis = analyze_compute_runtime_paths(resolved)
        self.assertEqual(analysis["rocm_generations"], ["amd-rocm-10.2"])
        self.assertEqual(analysis["issues"], [])

    def test_audit_process_maps_detects_hwcaps_wheels_and_rocm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "proc/12345"
            pdir.mkdir(parents=True)
            (pdir / "maps").write_text(
                "7f000000-7f001000 r-xp 00000000 08:01 1 /usr/lib/x86_64-linux-gnu/glibc-hwcaps/x86-64-v3/libfoo.so.1\n"
                "7f002000-7f003000 r-xp 00000000 08:01 2 /opt/venv/lib/python3.13/site-packages/torch.libs/libgomp.so.1\n"
                "7f004000-7f005000 r-xp 00000000 08:01 3 /opt/rocm/core-10.2/lib/libamdhip64.so.7\n",
                encoding="utf-8",
            )
            res = audit_process_maps(12345, root=root)
            self.assertTrue(res["passed"])
            self.assertEqual(res["mapped_dso_count"], 3)
            self.assertEqual(len(res["glibc_hwcaps_libs"]), 1)
            self.assertEqual(len(res["bundled_wheel_libs"]), 1)
            self.assertEqual(res["rocm_generations"], ["amd-rocm-10.2"])

    def test_clean_therock_passes_and_mixed_therock_rocm10_fails(self) -> None:
        clean_ldd = (
            "\tlibamdhip64.so.7 => /opt/smoothllm/therock/lib/libamdhip64.so.7 (0x00007f01)\n"
            "\tlibrocblas.so.4 => /opt/smoothllm/therock/lib/librocblas.so.4 (0x00007f02)\n"
            "\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f03)\n"
        )
        resolved, missing = parse_ldd_output(clean_ldd)
        self.assertEqual(missing, [])
        analysis = analyze_compute_runtime_paths(resolved)
        self.assertEqual(analysis["rocm_generations"], ["therock"])
        self.assertEqual(analysis["issues"], [])

        mixed_ldd = (
            "\tlibamdhip64.so.7 => /opt/smoothllm/therock/lib/libamdhip64.so.7 (0x00007f01)\n"
            "\tlibrocblas.so.4 => /opt/rocm/core-10.2/lib/librocblas.so.4 (0x00007f02)\n"
        )
        resolved_mixed, _ = parse_ldd_output(mixed_ldd)
        analysis_mixed = analyze_compute_runtime_paths(resolved_mixed)
        self.assertEqual(analysis_mixed["rocm_generations"], ["amd-rocm-10.2", "therock"])
        self.assertTrue(any("mixed ROCm generations" in i for i in analysis_mixed["issues"]))


if __name__ == "__main__":
    unittest.main()
