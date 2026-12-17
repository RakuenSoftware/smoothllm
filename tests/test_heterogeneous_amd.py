"""Unit tests for heterogeneous AMD (gfx1100 + gfx906) Radiance planning and MI50 gate (ADR-0006)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
import sys
import unittest

from smoothllm.adapters.base import HostDevice
from smoothllm.heterogeneous_amd import (
    evaluate_mi50_expansion_gate,
    partition_experts_by_capacity,
    plan_heterogeneous_amd,
    resolve_amd_kernel_plugin,
    validate_gfx906_operations,
)

GIB = 1024 ** 3


class TestHeterogeneousAMD(unittest.TestCase):
    def test_kernel_plugin_resolution_and_gfx906_op_guards(self) -> None:
        r3d = resolve_amd_kernel_plugin("gfx1100")
        v20 = resolve_amd_kernel_plugin("gfx906")
        self.assertIsNotNone(r3d)
        self.assertIsNotNone(v20)
        assert r3d is not None and v20 is not None
        self.assertEqual(r3d["plugin"], "libr3d.so")
        self.assertEqual(r3d["wave_size"], 32)
        self.assertEqual(v20["plugin"], "libv20.so")
        self.assertEqual(v20["wave_size"], 64)
        self.assertFalse(v20["native_fp8_matrix"])
        self.assertFalse(v20["native_bf16_matrix"])

        # Illegal native matrix ops on gfx906 must be explicitly rejected
        errs = validate_gfx906_operations(
            quantization="fp8",
            kv_cache_dtype="bf16",
            requested_ops=("wmma_fp8",),
        )
        self.assertEqual(len(errs), 3)
        self.assertEqual(validate_gfx906_operations(quantization="q8_0", kv_cache_dtype="q8_0"), [])

    def test_non_divisible_expert_partitioning_respects_unequal_vram(self) -> None:
        alloc, errs = partition_experts_by_capacity(
            total_experts=13,
            device_available_bytes=[
                ("0000:c3:00.0", 3 * GIB),
                ("0000:c4:00.0", 3 * GIB),
                ("0000:c5:00.0", 20 * GIB),
            ],
            expert_bytes_each=1 * GIB,
        )
        self.assertEqual(errs, [])
        self.assertEqual(sum(alloc.values()), 13)
        self.assertLessEqual(alloc["0000:c3:00.0"], 3)
        self.assertLessEqual(alloc["0000:c4:00.0"], 3)
        self.assertGreater(alloc["0000:c5:00.0"], alloc["0000:c3:00.0"])

        # Insufficient aggregate VRAM must return structured error
        _, short_errs = partition_experts_by_capacity(
            total_experts=128,
            device_available_bytes=[("0000:c3:00.0", 2 * GIB)],
            expert_bytes_each=512 * 1024 * 1024,
        )
        self.assertTrue(short_errs)

    def test_tp2_ep3_qwen4_q8_target_and_ep4_to_ep6_expansion(self) -> None:
        # 2x RX 7900 XTX (24 GiB) + 1x MI50 (32 GiB) = 80 GiB target
        xtx0 = HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * GIB, 24 * GIB)
        xtx1 = HostDevice("0000:c4:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * GIB, 24 * GIB)
        mi50_0 = HostDevice("0000:c5:00.0", "amd", "gfx906", "Instinct MI50", 32 * GIB, 32 * GIB)

        plan = plan_heterogeneous_amd(
            devices=[xtx0, xtx1, mi50_0],
            installed_kernel_plugins={"libr3d.so", "libv20.so"},
            model_id="qwen4-35b-a3b",
            total_experts=128,
            trunk_vram_bytes=4 * GIB,
            kv_cache_bytes=32 * GIB,
            total_expert_weight_bytes=30 * GIB,
            quantization="q8_0",
            kv_cache_dtype="q8_0",
            therock_installed=True,
        )
        self.assertTrue(plan.valid, plan.errors)
        self.assertTrue(plan.is_heterogeneous)
        self.assertTrue(plan.requires_therock_runtime)
        self.assertEqual(len(plan.tp_ranks), 2)
        self.assertEqual(len(plan.ep_ranks), 3)
        # Honesty rule: mixed gfx1100+gfx906 must NEVER claim physically_qualified from software alone
        self.assertEqual(plan.qualification_tier, "software_verified")
        self.assertEqual(sum(b.assigned_experts for b in plan.rank_bindings), 128)
        plugins_by_dev = {b.device_id: b.plugin for b in plan.rank_bindings}
        self.assertEqual(plugins_by_dev["0000:c3:00.0"], "libr3d.so")
        self.assertEqual(plugins_by_dev["0000:c4:00.0"], "libr3d.so")
        self.assertEqual(plugins_by_dev["0000:c5:00.0"], "libv20.so")
        # Rank cache keys differ by architecture
        self.assertNotEqual(plan.rank_bindings[0].cache_key, plan.rank_bindings[2].cache_key)

        # Natural EP=4..6 expansion (2x XTX + 4x MI50 = 176 GiB)
        extra_mi50s = [
            HostDevice(f"0000:c{6 + i}:00.0", "amd", "gfx906", "Instinct MI50", 32 * GIB, 32 * GIB)
            for i in range(3)
        ]
        ep6 = plan_heterogeneous_amd(
            devices=[xtx0, xtx1, mi50_0, *extra_mi50s],
            installed_kernel_plugins={"libr3d.so", "libv20.so"},
            model_id="qwen-air-125b",
            total_experts=128,
            trunk_vram_bytes=8 * GIB,
            kv_cache_bytes=28 * GIB,
            total_expert_weight_bytes=110 * GIB,
            quantization="q8_0",
            kv_cache_dtype="q8_0",
            therock_installed=True,
        )
        self.assertTrue(ep6.valid, ep6.errors)
        self.assertEqual(len(ep6.tp_ranks), 2)
        self.assertEqual(len(ep6.ep_ranks), 6)
        self.assertEqual(sum(b.assigned_experts for b in ep6.rank_bindings), 128)

    def test_rejects_missing_plugin_illegal_ops_and_unknown_vram_and_preserves_homogeneous_parity(self) -> None:
        xtx0 = HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * GIB, 24 * GIB)
        xtx1 = HostDevice("0000:c4:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * GIB, 24 * GIB)
        mi50 = HostDevice("0000:c5:00.0", "amd", "gfx906", "Instinct MI50", 32 * GIB, 32 * GIB)

        # Missing libv20.so and illegal fp8 quantization must fail
        bad = plan_heterogeneous_amd(
            devices=[xtx0, mi50],
            installed_kernel_plugins={"libr3d.so"},
            model_id="qwen4-35b-a3b",
            total_experts=64,
            trunk_vram_bytes=4 * GIB,
            kv_cache_bytes=8 * GIB,
            total_expert_weight_bytes=16 * GIB,
            quantization="fp8",
            kv_cache_dtype="bf16",
            therock_installed=False,
        )
        self.assertFalse(bad.valid)
        joined = "\n".join(bad.errors)
        self.assertIn("libv20.so", joined)
        self.assertIn("fp8", joined)
        self.assertIn("bf16", joined)
        self.assertTrue(bad.warnings)

        # Unknown VRAM must fail closed
        unk = HostDevice("0000:c6:00.0", "amd", "gfx906", "Instinct MI50", None, None)
        unk_plan = plan_heterogeneous_amd(
            devices=[xtx0, unk],
            installed_kernel_plugins={"libr3d.so", "libv20.so"},
            model_id="qwen4-35b-a3b",
            total_experts=16,
            trunk_vram_bytes=2 * GIB,
            kv_cache_bytes=4 * GIB,
            total_expert_weight_bytes=4 * GIB,
            quantization="q8_0",
            kv_cache_dtype="q8_0",
        )
        self.assertFalse(unk_plan.valid)
        self.assertIn("VRAM telemetry is unknown", "\n".join(unk_plan.errors))

        # Homogeneous dual-XTX regression parity (plus Stage B asymmetric VRAM cap emulation)
        xtx1_asym = HostDevice("0000:c4:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * GIB, 14 * GIB)
        homo = plan_heterogeneous_amd(
            devices=[xtx0, xtx1_asym],
            installed_kernel_plugins={"libr3d.so"},
            model_id="qwen4-35b-a3b",
            total_experts=128,
            trunk_vram_bytes=4 * GIB,
            kv_cache_bytes=12 * GIB,
            total_expert_weight_bytes=14 * GIB,
            quantization="q6_k",
            kv_cache_dtype="q8_0",
        )
        self.assertTrue(homo.valid, homo.errors)
        self.assertFalse(homo.is_heterogeneous)
        self.assertFalse(homo.requires_therock_runtime)
        self.assertEqual(homo.qualification_tier, "physically_qualified")
        self.assertGreater(homo.rank_bindings[0].assigned_experts, homo.rank_bindings[1].assigned_experts)

    def test_mi50_expansion_go_no_go_gate(self) -> None:
        passing = evaluate_mi50_expansion_gate(
            {
                "same_process_hip_abi_passed": True,
                "p2p_dma_matrix_passed": True,
                "determinism_3x_passed": True,
                "max_overhead_gib_per_gpu": 0.92,
                "six_x_512k_q8_passed": True,
                "soak_hours": 24.5,
                "soak_zero_hangs": True,
            }
        )
        self.assertTrue(passing["approved_for_additional_mi50"])
        self.assertEqual(passing["qualification_tier"], "physically_qualified")

        # Exceeding 1.0 GiB/GPU overhead or short soak must block approval
        failing = evaluate_mi50_expansion_gate(
            {
                "same_process_hip_abi_passed": True,
                "p2p_dma_matrix_passed": True,
                "determinism_3x_passed": True,
                "max_overhead_gib_per_gpu": 1.35,
                "six_x_512k_q8_passed": True,
                "soak_hours": 12.0,
                "soak_zero_hangs": True,
            }
        )
        self.assertFalse(failing["approved_for_additional_mi50"])
        self.assertEqual(failing["qualification_tier"], "software_verified")
        failed_names = {c["name"] for c in failing["checks"] if c["status"] == "fail"}
        self.assertEqual(failed_names, {"overhead_budget", "soak_24h"})


    def test_standalone_import_without_circular_dependency(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        proc = subprocess.run(
            [sys.executable, "-c", "import smoothllm.heterogeneous_amd"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
