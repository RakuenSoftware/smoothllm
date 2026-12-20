"""Unit tests for configurable N-bank host RAM striping and L3/CCX-spread planning."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smoothllm.adapters.base import (
    DeploymentIntent,
    HostDevice,
    HostInventory,
    InstallationReport,
    ModelRecord,
)
from smoothllm.adapters.llamacpp import LlamaCppAdapter
from smoothllm.adapters.radiance import RadianceAdapter
from smoothllm.adapters.strata import StrataAdapter
from smoothllm.ram_banks import (
    DEFAULT_BANK_ALIGNMENT_BYTES,
    DEFAULT_RAM_BANKS,
    build_ram_bank_env,
    choose_optimal_workers,
    plan_ram_banks,
    probe_l3_domains,
    validate_ram_banks,
)
from smoothllm.topology import probe_topology


class TestRamBanks(unittest.TestCase):
    def _make_3970x_sysfs(self, root: Path) -> None:
        # 1 NUMA node (NPS1), 8 L3 CCXs (4 cores per CCX)
        node0 = root / "sys/devices/system/node/node0"
        node0.mkdir(parents=True)
        (node0 / "cpulist").write_text("0-63\n", encoding="utf-8")
        for ccx in range(8):
            lo = ccx * 4
            hi = lo + 3
            for cpu in range(lo, hi + 1):
                cpath = root / f"sys/devices/system/cpu/cpu{cpu}/cache/index3"
                cpath.mkdir(parents=True)
                (cpath / "shared_cpu_list").write_text(f"{lo}-{hi}\n", encoding="utf-8")

    def test_default_16_banks_on_3970x_selects_8_spread_workers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_3970x_sysfs(root)

            domains = probe_l3_domains(root)
            self.assertEqual(len(domains), 8)

            plan = plan_ram_banks(64 * 1024**3, root=root)
            self.assertEqual(plan["ram_banks"], DEFAULT_RAM_BANKS)
            self.assertEqual(plan["ram_banks"], 16)
            self.assertEqual(plan["l3_domain_count"], 8)
            self.assertEqual(plan["recommended_read_workers"], 8)
            self.assertEqual(plan["recommended_omp_proc_bind"], "spread")
            self.assertEqual(plan["recommended_omp_places"], "cores")
            self.assertEqual(plan["recommended_prefetch_bytes"], 1024)
            self.assertEqual(plan["bank_bytes"] % DEFAULT_BANK_ALIGNMENT_BYTES, 0)
            self.assertEqual(len(plan["banks"]), 16)
            self.assertTrue(plan["evenly_divides_numa"])

            env = build_ram_bank_env(plan)
            self.assertEqual(env["SMOOTHLLM_RAM_BANKS"], "16")
            self.assertEqual(env["SMOOTHLLM_RAM_WORKERS"], "8")
            self.assertEqual(env["OMP_PROC_BIND"], "spread")
            self.assertEqual(env["OMP_PLACES"], "cores")

            topo = probe_topology(root)
            self.assertEqual(len(topo["l3_domains"]), 8)
            self.assertEqual(topo["ram_banks"]["default_banks"], 16)
            self.assertEqual(topo["ram_banks"]["recommended_read_workers"], 8)

    def test_configurable_banks_48_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for n in range(4):
                nd = root / f"sys/devices/system/node/node{n}"
                nd.mkdir(parents=True)
                (nd / "cpulist").write_text(f"{n * 16}-{n * 16 + 15}\n", encoding="utf-8")

            plan = plan_ram_banks(48 * 1024**3, ram_banks=48, root=root)
            self.assertEqual(plan["ram_banks"], 48)
            self.assertTrue(plan["evenly_divides_numa"])
            self.assertEqual(choose_optimal_workers(48, 12), 12)
            self.assertEqual(choose_optimal_workers(16, 12), 8)

            with self.assertRaises(ValueError):
                validate_ram_banks(0)
            with self.assertRaises(ValueError):
                validate_ram_banks(128)
            with self.assertRaises(ValueError):
                validate_ram_banks(True)  # type: ignore[arg-type]

    def test_adapters_emit_default_custom_and_validate_ram_banks(self) -> None:
        host = HostInventory(
            total_ram_bytes=256 * 1024**3,
            available_ram_bytes=200 * 1024**3,
            devices=(
                HostDevice(
                    device_id="gpu0",
                    vendor="amd",
                    name="Radeon RX 7900 XTX",
                    arch="gfx1100",
                    total_vram_bytes=24 * 1024**3,
                    free_vram_bytes=24 * 1024**3,
                ),
            ),
        )
        model = ModelRecord(
            id="qwen3-test",
            name="Qwen3 Test",
            format="gguf",
            local_path="/var/lib/smoothllm/models/qwen3-test.gguf",
            size_bytes=8 * 1024**3,
            architecture="qwen3",
            quantization="q4_k_m",
        )

        cases = [
            (
                "radiance",
                RadianceAdapter(),
                InstallationReport(
                    engine_id="radiance",
                    installed=True,
                    binary_path="/usr/bin/radiance",
                    version="2.11.0.31",
                    binary_sha256="deadbeef",
                    backends=("hip",),
                ),
                {"backend": "hip"},
            ),
            (
                "llamacpp",
                LlamaCppAdapter(),
                InstallationReport(
                    engine_id="llamacpp",
                    installed=True,
                    binary_path="/usr/bin/llama-server",
                    version="1.2.0",
                    binary_sha256="deadbeef",
                    backends=("hip", "cpu"),
                ),
                {"backend": "hip"},
            ),
            (
                "strata",
                StrataAdapter(),
                InstallationReport(
                    engine_id="strata",
                    installed=True,
                    binary_path="/usr/bin/strata-control",
                    version="0.2.33",
                    binary_sha256="deadbeef",
                    backends=("hip-rx7900",),
                    plugins={"hip-rx7900": ("flash_next",)},
                ),
                {"backend": "hip-rx7900"},
            ),
        ]

        for engine_id, adapter, install, kwargs in cases:
            with self.subTest(engine=engine_id):
                default_intent = DeploymentIntent(
                    deployment_id=f"{engine_id}-default",
                    model_id=model.id,
                    engine_id=engine_id,  # type: ignore[arg-type]
                    alias=model.id,
                    device_pool=("gpu0",),
                    backend=kwargs["backend"],
                )
                plan = adapter.estimate_resources(default_intent, model, host)
                spec = adapter.validate_and_render(default_intent, model, plan, install, host)
                self.assertTrue(spec.valid, f"{engine_id} default issues: {spec.issues}")
                self.assertEqual(spec.env["SMOOTHLLM_RAM_BANKS"], "16")
                self.assertEqual(spec.env["OMP_PROC_BIND"], "spread")
                self.assertEqual(spec.env["OMP_PLACES"], "cores")
                self.assertEqual(spec.effective_config["ram_banks"], 16)

                custom_intent = DeploymentIntent(
                    deployment_id=f"{engine_id}-custom",
                    model_id=model.id,
                    engine_id=engine_id,  # type: ignore[arg-type]
                    alias=model.id,
                    device_pool=("gpu0",),
                    backend=kwargs["backend"],
                    extra_options={"ram_banks": 48},
                )
                custom_plan = adapter.estimate_resources(custom_intent, model, host)
                custom_spec = adapter.validate_and_render(custom_intent, model, custom_plan, install, host)
                self.assertTrue(custom_spec.valid, f"{engine_id} custom issues: {custom_spec.issues}")
                self.assertEqual(custom_spec.env["SMOOTHLLM_RAM_BANKS"], "48")
                self.assertEqual(custom_spec.effective_config["ram_banks"], 48)

                bad_intent = DeploymentIntent(
                    deployment_id=f"{engine_id}-bad",
                    model_id=model.id,
                    engine_id=engine_id,  # type: ignore[arg-type]
                    alias=model.id,
                    device_pool=("gpu0",),
                    backend=kwargs["backend"],
                    extra_options={"ram_banks": 0},
                )
                bad_plan = adapter.estimate_resources(bad_intent, model, host)
                bad_spec = adapter.validate_and_render(bad_intent, model, bad_plan, install, host)
                self.assertFalse(bad_spec.valid)
                self.assertTrue(
                    any(i.code == "invalid_ram_banks" for i in bad_spec.issues),
                    f"expected invalid_ram_banks in {bad_spec.issues}",
                )


if __name__ == "__main__":
    unittest.main()
