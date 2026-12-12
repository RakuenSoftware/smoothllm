"""Unit tests for system probes and rollback inspection."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smoothllm.rollback import (
    build_rollback_plan,
    inspect_rollback_status,
    load_last_known_good,
    parse_grub_defaults,
    parse_grub_menuentries,
    record_known_good_snapshot,
)
from smoothllm.system import (
    check_host_idle,
    collect_sleep_eligibility_report,
    parse_cpuinfo,
    parse_meminfo,
    parse_os_release,
    probe_guardrails,
    probe_memory,
    probe_sensors,
)


class TestSystemProbes(unittest.TestCase):
    def test_parse_os_release(self) -> None:
        raw = 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nID=debian\nVERSION_CODENAME=trixie\n'
        parsed = parse_os_release(raw)
        self.assertEqual(parsed["ID"], "debian")
        self.assertEqual(parsed["VERSION_CODENAME"], "trixie")

    def test_parse_cpuinfo(self) -> None:
        raw = (
            "processor\t: 0\n"
            "model name\t: AMD Ryzen Threadripper 3970X 32-Core Processor\n"
            "physical id\t: 0\n"
            "core id\t\t: 0\n"
            "flags\t\t: fpu sse4_2 avx avx2 fma f16c\n\n"
            "processor\t: 1\n"
            "model name\t: AMD Ryzen Threadripper 3970X 32-Core Processor\n"
            "physical id\t: 0\n"
            "core id\t\t: 0\n"
            "flags\t\t: fpu sse4_2 avx avx2 fma f16c\n"
        )
        info = parse_cpuinfo(raw)
        self.assertEqual(info["logical_cpus"], 2)
        self.assertEqual(info["physical_cores"], 1)
        self.assertIn("avx2", info["isa_flags"])
        self.assertNotIn("avx512f", info["isa_flags"])
        self.assertEqual(info["x86_64_hwcaps_level"], "x86-64-v3")

    def test_parse_meminfo(self) -> None:
        raw = "MemTotal:       263782400 kB\nMemAvailable:   250000000 kB\nHugePages_Total:       0\n"
        info = parse_meminfo(raw)
        self.assertEqual(info["MemTotal"], 263782400 * 1024)
        self.assertEqual(info["HugePages_Total"], 0)

    def test_probe_memory_reads_thp_ttm_psi_and_numa_distances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "proc/pressure").mkdir(parents=True)
            (root / "proc/sys/kernel").mkdir(parents=True)
            (root / "sys/kernel/mm/transparent_hugepage").mkdir(parents=True)
            (root / "sys/kernel/mm/lru_gen").mkdir(parents=True)
            (root / "sys/module/ttm/parameters").mkdir(parents=True)
            (root / "sys/devices/system/node/node0").mkdir(parents=True)

            (root / "proc/meminfo").write_text(
                "MemTotal: 1048576 kB\nMemAvailable: 524288 kB\nHugePages_Total: 4\n",
                encoding="utf-8",
            )
            (root / "sys/kernel/mm/transparent_hugepage/enabled").write_text(
                "always [madvise] never\n", encoding="utf-8"
            )
            (root / "proc/sys/kernel/numa_balancing").write_text("1\n", encoding="utf-8")
            (root / "sys/kernel/mm/lru_gen/enabled").write_text("0x0007\n", encoding="utf-8")
            (root / "sys/module/ttm/parameters/pages_limit").write_text("1000\n", encoding="utf-8")
            (root / "sys/devices/system/node/node0/cpulist").write_text("0-15\n", encoding="utf-8")
            (root / "sys/devices/system/node/node0/distance").write_text("10 20\n", encoding="utf-8")
            (root / "proc/pressure/memory").write_text(
                "some avg10=1.25 avg60=0.50 avg300=0.10 total=100\n"
                "full avg10=0.10 avg60=0.05 avg300=0.00 total=10\n",
                encoding="utf-8",
            )

            mem = probe_memory(root=root)
            self.assertEqual(mem["thp_enabled"], "madvise")
            self.assertEqual(mem["numa_balancing"], "1")
            self.assertEqual(mem["mglru_enabled"], "0x0007")
            self.assertEqual(mem["ttm_pages_limit"], 1000)
            self.assertEqual(mem["ttm_limit_bytes"], 1000 * mem["page_size_bytes"])
            self.assertEqual(mem["numa_nodes"][0]["distances"], [10, 20])
            self.assertAlmostEqual(mem["psi"]["memory"]["some_avg10"], 1.25)

            gr = probe_guardrails(env={}, root=root)
            self.assertTrue(gr["static_hugepages_reserved"])

    def test_check_host_idle_detects_busy_load_and_vram(self) -> None:
        busy_report = {
            "cpu": {"logical_cpus": 8},
            "load": {"load_1m": 4.5},
            "gpus": {
                "drm_devices": [
                    {
                        "card": "card0",
                        "vram_total_bytes": 24 * 1024**3,
                        "vram_used_bytes": 20 * 1024**3,
                    }
                ]
            },
        }
        is_idle, reasons = check_host_idle(busy_report)
        self.assertFalse(is_idle)
        self.assertEqual(len(reasons), 2)

        idle_report = {
            "cpu": {"logical_cpus": 64},
            "load": {"load_1m": 0.4},
            "gpus": {
                "drm_devices": [
                    {
                        "card": "card0",
                        "vram_total_bytes": 24 * 1024**3,
                        "vram_used_bytes": 128 * 1024**2,
                    }
                ]
            },
        }
        is_idle, reasons = check_host_idle(idle_report)
        self.assertTrue(is_idle)
        self.assertEqual(reasons, [])

    def test_probe_guardrails_flags_ld_preload_and_unsafe_cmdline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc").mkdir()
            (root / "proc").mkdir()
            (root / "etc/ld.so.preload").write_text("/usr/lib/libmimalloc.so\n", encoding="utf-8")
            (root / "proc/cmdline").write_text(
                "BOOT_IMAGE=/vmlinuz root=/dev/nvme0n1p2 mitigations=off iommu=off\n",
                encoding="utf-8",
            )
            (root / "proc/sys/net/core").mkdir(parents=True)
            (root / "proc/sys/net/core/busy_poll").write_text("50\n", encoding="utf-8")
            gr = probe_guardrails(
                env={"LD_LIBRARY_PATH": "/custom/lib", "OMP_NUM_THREADS": "8"},
                root=root,
            )
            self.assertIn("LD_LIBRARY_PATH", gr["env_overrides"])
            self.assertIn("OMP_NUM_THREADS", gr["env_overrides"])
            self.assertEqual(gr["etc_ld_so_preload"], "/usr/lib/libmimalloc.so")
            self.assertEqual(gr["unsafe_kernel_cmdline"], ["mitigations=off", "iommu=off"])
            self.assertTrue(gr["global_busy_poll_enabled"])

    def test_probe_sensors_reads_hwmon_temps_and_power(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hw0 = root / "sys/class/hwmon/hwmon0"
            hw0.mkdir(parents=True)
            (hw0 / "name").write_text("amdgpu\n", encoding="utf-8")
            (hw0 / "temp1_label").write_text("edge\n", encoding="utf-8")
            (hw0 / "temp1_input").write_text("54200\n", encoding="utf-8")
            (hw0 / "power1_label").write_text("PPT\n", encoding="utf-8")
            (hw0 / "power1_average").write_text("42500000\n", encoding="utf-8")

            sensors = probe_sensors(root=root)
            self.assertEqual(len(sensors), 1)
            self.assertEqual(sensors[0]["name"], "amdgpu")
            self.assertEqual(sensors[0]["temps_c"]["edge"], 54.2)
            self.assertEqual(sensors[0]["power_w"]["PPT"], 42.5)

    def test_collect_sleep_eligibility_report_skips_heavy_subprocesses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "proc").mkdir()
            (root / "proc/loadavg").write_text("0.15 0.10 0.05 1/200 123\n", encoding="utf-8")
            with mock.patch("smoothllm.system._run_cmd") as mock_cmd:
                report = collect_sleep_eligibility_report(root=root)
            self.assertIn("cpu", report)
            self.assertIn("gpus", report)
            self.assertEqual(report["load"]["load_1m"], 0.15)
            for call in mock_cmd.call_args_list:
                cmd = call.args[0][0]
                self.assertNotIn(cmd, ("vulkaninfo", "tuned-adm", "dpkg-query"))


class TestRollbackInspection(unittest.TestCase):
    def test_parse_grub_and_exclude_experimental_from_fallbacks(self) -> None:
        defaults = parse_grub_defaults('GRUB_DEFAULT="saved"\n# comment\nGRUB_TIMEOUT=5\n')
        self.assertEqual(defaults["GRUB_DEFAULT"], "saved")

        grub_cfg = (
            "menuentry 'Debian GNU/Linux, with Linux 7.2.15-87-smoothkernel' {\n}\n"
            "menuentry 'Debian GNU/Linux, with Linux 6.12.118+deb13-amd64' {\n}\n"
        )
        entries = parse_grub_menuentries(grub_cfg)
        self.assertEqual(len(entries), 2)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "boot/grub").mkdir(parents=True)
            (root / "etc/default").mkdir(parents=True)
            (root / "boot/vmlinuz-7.2.15-87-smoothkernel").touch()
            (root / "boot/vmlinuz-7.2.15-89-smoothkernel-exp-bore-off").touch()
            (root / "boot/vmlinuz-6.12.118+deb13-amd64").touch()
            (root / "etc/default/grub").write_text("GRUB_DEFAULT=0\n", encoding="utf-8")
            (root / "boot/grub/grub.cfg").write_text(grub_cfg, encoding="utf-8")

            status = inspect_rollback_status(root=root)
            self.assertTrue(status["rollback_available"])
            self.assertNotIn(
                "7.2.15-89-smoothkernel-exp-bore-off",
                status["fallback_candidates"],
            )
            self.assertIn("7.2.15-87-smoothkernel", status["fallback_candidates"])

    def test_snapshot_record_and_rollback_plan_with_package_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = Path(tmp) / "snapshots"
            lkg_report = {
                "kernel": {"release": "7.2.15-87-smoothkernel"},
                "runtimes": {
                    "tuned_active": "smoothllm-general",
                    "tracked_packages": {
                        "mesa-vulkan-drivers": "26.1.6-1~bpo13+1",
                        "amdrocm10.2-gfx1100": "10.2.0-1",
                    },
                },
            }
            record_known_good_snapshot(
                report=lkg_report,
                tuple_id="smoothllm-0.1-gfx1100-candidate",
                verified=True,
                snapshot_dir=snap_dir,
            )
            loaded = load_last_known_good(snap_dir)
            self.assertIsNotNone(loaded)

            current_report = {
                "kernel": {"release": "7.2.16-90-smoothkernel"},
                "runtimes": {
                    "tracked_packages": {
                        "mesa-vulkan-drivers": "26.2.0-1~bpo13+1",
                        "amdrocm10.2-gfx1100": "10.2.0-1",
                    }
                },
            }
            rb_status = {
                "current_kernel": "7.2.16-90-smoothkernel",
                "installed_kernels": [
                    {"release": "7.2.16-90-smoothkernel", "is_current": True, "is_experimental_variant": False},
                    {"release": "7.2.15-87-smoothkernel", "is_current": False, "is_experimental_variant": False},
                ],
                "fallback_candidates": ["7.2.15-87-smoothkernel"],
                "grub_menuentries": [
                    "Debian GNU/Linux, with Linux 7.2.16-90-smoothkernel",
                    "Debian GNU/Linux, with Linux 7.2.15-87-smoothkernel",
                ],
            }
            plan = build_rollback_plan(current_report, rb_status, snapshot=loaded)
            self.assertEqual(plan["target_kernel"], "7.2.15-87-smoothkernel")
            self.assertEqual(
                plan["grub_menuentry"],
                "Debian GNU/Linux, with Linux 7.2.15-87-smoothkernel",
            )
            self.assertTrue(any("grub-reboot" in c for c in plan["commands"]))
            self.assertTrue(
                any("mesa-vulkan-drivers=26.1.6-1~bpo13+1" in c for c in plan["commands"])
            )


if __name__ == "__main__":
    unittest.main()
