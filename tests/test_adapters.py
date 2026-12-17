"""Contract tests for all three P0 EngineAdapters and heterogeneous AMD planning (ADR-0002/0006/0007)."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from smoothllm.adapters import (
    DeploymentIntent,
    HostDevice,
    HostInventory,
    LlamaCppAdapter,
    ModelRecord,
    RadianceAdapter,
    StrataAdapter,
    create_default_registry,
    detect_legacy_radiance_setup,
    read_gguf_metadata,
)
from smoothllm.heterogeneous_amd import partition_experts_by_capacity, plan_heterogeneous_amd
from smoothllm.radiance import parse_radiance_yaml_all_models, snapshot_radiance_config


def _write_minimal_gguf(path: Path, kv_pairs: dict[str, tuple[int, object]]) -> None:
    """Write a valid GGUF v3 binary header for stdlib reader testing."""
    with path.open("wb") as handle:
        handle.write(b"GGUF")
        handle.write(struct.pack("<IQQ", 3, 0, len(kv_pairs)))
        for key, (vtype, value) in kv_pairs.items():
            kb = key.encode("utf-8")
            handle.write(struct.pack("<Q", len(kb)))
            handle.write(kb)
            handle.write(struct.pack("<I", vtype))
            if vtype == 8:  # string
                vb = str(value).encode("utf-8")
                handle.write(struct.pack("<Q", len(vb)))
                handle.write(vb)
            elif vtype == 4:  # uint32
                handle.write(struct.pack("<I", int(value)))  # type: ignore[arg-type]


class TestEngineAdapters(unittest.TestCase):
    def _dual_xtx_plus_mi50_host(self, tmp: Path, *, therock: bool = True) -> HostInventory:
        therock_root = tmp / "therock"
        if therock:
            therock_root.mkdir(parents=True, exist_ok=True)
        aimee_bin = tmp / "aimee-native"
        aimee_bin.write_text("#!/bin/sh\necho 0.1.0\n", encoding="utf-8")
        return HostInventory(
            devices=(
                HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX 0", 24 * 1024**3, 24 * 1024**3),
                HostDevice("0000:c4:00.0", "amd", "gfx1100", "RX 7900 XTX 1", 24 * 1024**3, 24 * 1024**3),
                HostDevice("0000:81:00.0", "amd", "gfx906", "Instinct MI50 32G", 32 * 1024**3, 32 * 1024**3),
            ),
            total_ram_bytes=256 * 1024**3,
            available_ram_bytes=220 * 1024**3,
            therock_root=therock_root,
            aimee_native_installed=True,
            aimee_native_binary=aimee_bin,
        )

    def test_llamacpp_gguf_parsing_slot_save_path_and_strict_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            bin_path = t / "llama-server"
            bin_path.write_text("#!/bin/sh\necho b1234\n", encoding="utf-8")
            pdir = t / "plugins"
            pdir.mkdir()
            (pdir / "libggml-cpu-x64.so").write_bytes(b"so")
            (pdir / "libggml-hip.so").write_bytes(b"so")
            (pdir / "libggml-vulkan.so").write_bytes(b"so")

            gguf_path = t / "gemma4-e4b.gguf"
            _write_minimal_gguf(
                gguf_path,
                {
                    "general.architecture": (8, "gemma4"),
                    "general.name": (8, "gemma4-e4b"),
                    "gemma4.block_count": (4, 42),
                    "gemma4.embedding_length": (4, 2560),
                    "gemma4.attention.head_count": (4, 8),
                    "gemma4.attention.head_count_kv": (4, 4),
                    "gemma4.attention.key_length": (4, 256),
                },
            )
            meta = read_gguf_metadata(gguf_path)
            self.assertEqual(meta["architecture"], "gemma4")
            self.assertEqual(meta["num_hidden_layers"], 42)

            host = self._dual_xtx_plus_mi50_host(t)
            adapter = LlamaCppAdapter(binary_path=bin_path, plugin_dir=pdir, slots_root=t / "slots")
            install = adapter.probe_installation(host)
            self.assertTrue(install.installed)
            self.assertIn("hip", install.backends)
            self.assertIn("vulkan", install.backends)

            model = ModelRecord(
                id="mdl-gemma4-e4b",
                name="Gemma4 E4B",
                local_path=str(gguf_path),
                size_bytes=5 * 1024**3,
                format="gguf",
            )
            compat = adapter.inspect_model(model, install, host)
            self.assertTrue(compat.compatible)
            self.assertTrue(compat.aimee_native.supported)
            self.assertEqual(compat.aimee_native.adapter_id, "gemma4-e4b")
            self.assertTrue(compat.aimee_native.default_enabled)

            # Default-on aimee_native injects --slot-save-path and emits serve-llamacpp bridge
            intent = DeploymentIntent(
                deployment_id="dep-g4",
                alias="gemma4",
                engine_id="llamacpp",
                model_id=model.id,
                device_pool=("0000:c3:00.0",),
                max_tokens_per_seq=8192,
                max_num_seqs=2,
                kv_cache_dtype="q8_0",
            )
            plan = adapter.estimate_resources(intent, model, host)
            self.assertEqual(plan.estimate_confidence, "measured_metadata")
            self.assertGreater(plan.staging_disk_bytes, 0)
            spec = adapter.validate_and_render(intent, model, plan, install, host)
            self.assertTrue(spec.valid)
            self.assertIn("--slot-save-path", spec.argv)
            self.assertIn("16384", spec.argv)  # 8192 * 2 explicit total -c
            self.assertEqual(spec.aimee_native_bridge["systemd_unit"], "smoothllm-aimee-native@dep-g4.service")
            self.assertIn("serve-llamacpp", spec.aimee_native_bridge["argv"])

            # Unknown option must be rejected, never silently dropped
            bad_intent = DeploymentIntent(
                deployment_id="dep-bad",
                alias="bad",
                engine_id="llamacpp",
                model_id=model.id,
                device_pool=("0000:c3:00.0",),
                extra_options={"totally_unknown_flag": True},
            )
            bad_spec = adapter.validate_and_render(bad_intent, model, plan, install, host)
            self.assertFalse(bad_spec.valid)
            self.assertTrue(any(i.code == "unsupported_option" for i in bad_spec.issues))

    def test_radiance_heterogeneous_amd_tp2_ep3_and_deltanet_aimee_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            bin_path = t / "radiance"
            bin_path.write_text("#!/bin/sh\necho 2.10.1\n", encoding="utf-8")
            lib_dir = t / "lib"
            (lib_dir / "arch").mkdir(parents=True)
            (lib_dir / "arch/qwen4exp_fp8.so").write_bytes(b"so")
            (lib_dir / "libr3d.so").write_bytes(b"so")
            (lib_dir / "libv20.so").write_bytes(b"so")

            host = self._dual_xtx_plus_mi50_host(t, therock=True)
            adapter = RadianceAdapter(binary_path=bin_path, lib_dir=lib_dir, deployments_etc_dir=t / "etc")
            install = adapter.probe_installation(host)
            self.assertTrue(install.installed)
            self.assertIn("libr3d.so", install.plugins["kernels"])
            self.assertIn("libv20.so", install.plugins["kernels"])

            # Qwen4 35B A3B Q8 with 6 x 512K Q8 KV across 2x XTX (48G) + 1x MI50 (32G) = 80G
            qwen4 = ModelRecord(
                id="mdl-qwen4-35b",
                name="Qwen4 35B A3B",
                architecture="qwen4exp_fp8",
                local_path="/var/lib/smoothllm/models/qwen4-q8.rad",
                size_bytes=int(34.6 * 1024**3),
                format="rad",
                quantization="q8_0",
                metadata={
                    "aimee_native_adapter_id": "qwen4-35b-a3b",
                    "num_hidden_layers": 48,
                    "num_attention_layers": 10,
                    "num_key_value_heads": 2,
                    "head_dim": 256,
                    "num_local_experts": 127,  # deliberately non-divisible by 3
                    "has_gated_deltanet": True,
                    "has_ple": True,
                },
            )
            intent = DeploymentIntent(
                deployment_id="dep-qwen4-het",
                alias="qwen4-het",
                engine_id="radiance",
                model_id=qwen4.id,
                device_pool=("0000:c3:00.0", "0000:c4:00.0", "0000:81:00.0"),
                max_tokens_per_seq=524288,
                max_num_seqs=6,
                kv_cache_dtype="q8_0",
                quantization="q8_0",
            )
            plan = adapter.estimate_resources(intent, qwen4, host)
            spec = adapter.validate_and_render(intent, qwen4, plan, install, host)
            self.assertTrue(spec.valid, msg=str(spec.issues))
            # Isolated TheRock env without HSA_OVERRIDE_GFX_VERSION
            self.assertIn("ROCM_PATH", spec.env)
            self.assertNotIn("HSA_OVERRIDE_GFX_VERSION", spec.env)
            # Decoupled TP=2 on XTXs + EP=3 across XTXs + MI50
            het = spec.effective_config["heterogeneous_plan"]
            self.assertEqual(het["tp_size"], 2)
            self.assertEqual(het["ep_size"], 3)
            self.assertEqual(het["qualification_tier"], "software_verified")
            self.assertEqual(sum(b["assigned_experts"] for b in het["rank_bindings"]), 127)
            # Hybrid DeltaNet Aimee Native flags injected
            yaml_out = spec.config_files["radiance.yaml"]
            self.assertIn("prefix-cache-mib: 4096", yaml_out)
            self.assertIn("prefix-resume: nearest", yaml_out)
            self.assertIn("checkpoint-policy: tip-only", yaml_out)
            self.assertIn("checkpoint-slots: 32", yaml_out)
            self.assertIn("serve-radiance", spec.aimee_native_bridge["argv"])

            # Reject native FP8 quantization on gfx906 (MI50 lacks FP8 matrix ISA)
            fp8_intent = DeploymentIntent(
                deployment_id="dep-qwen4-fp8",
                alias="qwen4-fp8",
                engine_id="radiance",
                model_id=qwen4.id,
                device_pool=("0000:c3:00.0", "0000:81:00.0"),
                quantization="fp8",
                kv_cache_dtype="fp8",
            )
            fp8_spec = adapter.validate_and_render(fp8_intent, qwen4, plan, install, host)
            self.assertFalse(fp8_spec.valid)
            self.assertTrue(any("gfx906" in i.message for i in fp8_spec.issues))

    def test_strata_enforces_sm80_and_forbids_mixed_gfx906_gfx1100(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            ctrl = t / "strata-control"
            ctrl.write_text("#!/bin/sh\necho 0.2.33\n", encoding="utf-8")
            lib_dir = t / "strata"
            (lib_dir / "cuda13").mkdir(parents=True)
            (lib_dir / "cuda13/strata-engine").write_bytes(b"bin")
            (lib_dir / "hip-rx7900").mkdir(parents=True)
            (lib_dir / "hip-rx7900/strata-engine").write_bytes(b"bin")

            adapter = StrataAdapter(lib_dir=lib_dir, control_binary=ctrl)
            model = ModelRecord(
                id="mdl-qwen4",
                name="Qwen4 35B A3B",
                architecture="qwen4",
                size_bytes=20 * 1024**3,
                format="gguf",
                metadata={"aimee_native_adapter_id": "qwen4-35b-a3b", "num_hidden_layers": 40, "num_key_value_heads": 2, "head_dim": 256},
            )

            # 1. Mixed gfx1100 + gfx906 must be rejected (wave32 vs wave64 mutually exclusive)
            mixed_host = self._dual_xtx_plus_mi50_host(t)
            install = adapter.probe_installation(mixed_host)
            mixed_intent = DeploymentIntent(
                deployment_id="dep-strata-mixed",
                alias="strata-mixed",
                engine_id="strata",
                model_id=model.id,
                device_pool=("0000:c3:00.0", "0000:81:00.0"),
            )
            plan = adapter.estimate_resources(mixed_intent, model, mixed_host)
            spec = adapter.validate_and_render(mixed_intent, model, plan, install, mixed_host)
            self.assertFalse(spec.valid)
            self.assertTrue(any(i.code == "strata_mixed_wave32_wave64_forbidden" for i in spec.issues))

            # 2. Pre-Ampere NVIDIA (< sm_80) must be rejected
            turing_host = HostInventory(
                devices=(HostDevice("0000:01:00.0", "nvidia", "sm_75", "RTX 2080", 8 * 1024**3, 8 * 1024**3, compute_capability=(7, 5)),),
                aimee_native_installed=True,
                aimee_native_binary=t / "aimee-native",
            )
            turing_intent = DeploymentIntent(
                deployment_id="dep-turing",
                alias="turing",
                engine_id="strata",
                model_id=model.id,
                device_pool=("0000:01:00.0",),
            )
            turing_spec = adapter.validate_and_render(turing_intent, model, plan, install, turing_host)
            self.assertFalse(turing_spec.valid)
            self.assertTrue(any(i.code == "strata_cuda_min_sm80" for i in turing_spec.issues))

            # 3. RTX 5080 (sm_120) succeeds and injects prefix cache + serve-strata
            blackwell_host = HostInventory(
                devices=(HostDevice("0000:01:00.0", "nvidia", "sm_120", "RTX 5080", 16 * 1024**3, 16 * 1024**3, compute_capability=(12, 0)),),
                aimee_native_installed=True,
                aimee_native_binary=t / "aimee-native",
            )
            bw_intent = DeploymentIntent(
                deployment_id="dep-5080",
                alias="qwen4-5080",
                engine_id="strata",
                model_id=model.id,
                device_pool=("0000:01:00.0",),
            )
            bw_plan = adapter.estimate_resources(bw_intent, model, blackwell_host)
            bw_spec = adapter.validate_and_render(bw_intent, model, bw_plan, install, blackwell_host)
            self.assertTrue(bw_spec.valid, msg=str(bw_spec.issues))
            self.assertIn("--prefix-cache", bw_spec.argv)
            self.assertEqual(bw_spec.env["STRATA_PROFILE"], "aimee-native")
            self.assertIn("serve-strata", bw_spec.aimee_native_bridge["argv"])

    def test_multi_model_radiance_adoption_preserves_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "radiance.yaml"
            cfg.write_text(
                "server:\n  port: 8000\nmodels:\n"
                "  qwen4:\n    tp: 2\n    kv-cache-dtype: i8\n"
                "  embedder:\n    tp: 1\n    kv-cache-dtype: f16\n",
                encoding="utf-8",
            )
            parsed = parse_radiance_yaml_all_models(cfg.read_text(encoding="utf-8"))
            self.assertEqual(set(parsed["models"].keys()), {"qwen4", "embedder"})
            legacy = detect_legacy_radiance_setup(config_path=cfg, systemd_etc_dir=Path(tmp))
            self.assertTrue(legacy["present"])
            self.assertTrue(legacy["has_sibling_models"])
            snap = snapshot_radiance_config(cfg)
            self.assertIsNotNone(snap)
            self.assertTrue(snap.is_file())

    def test_registry_has_all_three_p0_engines(self) -> None:
        reg = create_default_registry()
        self.assertEqual({a.engine_id for a in reg.all()}, {"llamacpp", "radiance", "strata"})


if __name__ == "__main__":
    unittest.main()
