"""Contract tests for all three P0 EngineAdapters and heterogeneous AMD planning (ADR-0002/0006/0007)."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from smoothllm.adapters import (
    ArtifactPrepRequest,
    RuntimeInstance,
    DeploymentIntent,
    HostDevice,
    HostInventory,
    LlamaCppAdapter,
    ModelRecord,
    RadianceAdapter,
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

    def test_registry_has_default_llamacpp_and_radiance_engines(self) -> None:
        reg = create_default_registry()
        self.assertEqual({a.engine_id for a in reg.all()}, {"llamacpp", "radiance", "smoothinfer"})

    def test_adapters_prepare_artifact_probe_runtime_and_reject_dropped_options(self) -> None:
        class _HealthHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"ok")
                elif self.path == "/bridge-503":
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b"authority unavailable")
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = HTTPServer(("127.0.0.1", 0), _HealthHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            reg = create_default_registry()
            host = HostInventory(
                devices=(
                    HostDevice(
                        device_id="0000:c3:00.0",
                        vendor="amd",
                        arch="gfx1100",
                        name="RX 7900 XTX",
                        total_vram_bytes=24 * (1024 ** 3),
                        free_vram_bytes=22 * (1024 ** 3),
                    ),
                    HostDevice(
                        device_id="0000:00:02.0",
                        vendor="intel",
                        arch=None,
                        name="Unknown Intel GPU",
                        total_vram_bytes=None,
                        free_vram_bytes=None,
                    ),
                ),
                total_ram_bytes=64 * (1024 ** 3),
                available_ram_bytes=56 * (1024 ** 3),
                aimee_native_installed=True,
            )
            with tempfile.TemporaryDirectory() as tmp:
                mdl = ModelRecord(
                    id="mdl-test",
                    name="gemma4-e4b",
                    architecture="gemma4",
                    local_path=str(Path(tmp) / "gemma4-e4b.safetensors"),
                    size_bytes=4 * (1024 ** 3),
                    format="safetensors",
                    metadata={"num_hidden_layers": 42, "hidden_size": 2560, "num_attention_heads": 16, "num_key_value_heads": 8},
                )
                for adapter in reg.all():
                    # 1. prepare_artifact contract with progress callback
                    events: list[tuple[int, int, str]] = []
                    art = adapter.prepare_artifact(
                        ArtifactPrepRequest(model=mdl, target_dir=Path(tmp), dry_run=True),
                        progress=lambda c, t, m: events.append((c, t, m)),
                    )
                    self.assertEqual(art.engine_id, adapter.engine_id)
                    self.assertTrue(art.cache_key)
                    self.assertEqual(len(events), 1)

                    # 2. probe_runtime distinguishes ready vs fail-closed 503 bridge
                    tel_ok = adapter.probe_runtime(
                        RuntimeInstance(
                            deployment_id="dep-1",
                            systemd_unit="smoothllm-deploy@dep-1.service",
                            health_url=f"http://127.0.0.1:{port}/health",
                            listen_port=port,
                        )
                    )
                    self.assertTrue(tel_ok.reachable)
                    self.assertEqual(tel_ok.readiness, "ready")

                    tel_503 = adapter.probe_runtime(
                        RuntimeInstance(
                            deployment_id="dep-1",
                            systemd_unit="smoothllm-deploy@dep-1.service",
                            health_url=f"http://127.0.0.1:{port}/health",
                            listen_port=port,
                            aimee_native_unit="smoothllm-aimee-native@dep-1.service",
                            aimee_native_health_url=f"http://127.0.0.1:{port}/bridge-503",
                        )
                    )
                    self.assertEqual(tel_503.readiness, "degraded")
                    self.assertEqual(tel_503.aimee_native_status_code, 503)

                    # 3. Unsupported speculative_method must be rejected, never silently dropped
                    bad_spec_intent = DeploymentIntent(
                        deployment_id="dep-spec",
                        alias="spec-test",
                        engine_id=adapter.engine_id,
                        model_id=mdl.id,
                        device_pool=("0000:c3:00.0",),
                        speculative_method="magic_unsupported",
                    )
                    inst = adapter.probe_installation(host)
                    plan = adapter.estimate_resources(bad_spec_intent, mdl, host)
                    rendered = adapter.validate_and_render(bad_spec_intent, mdl, plan, inst, host)
                    self.assertFalse(rendered.valid)
                    self.assertIn("unsupported_speculative_method", {i.code for i in rendered.issues})

                # LlamaCpp handles arch=None in describe_capabilities & rejects unknown device_pool IDs
                llama = reg.get("llamacpp")
                l_inst = llama.probe_installation(host)
                l_caps = llama.describe_capabilities(l_inst, host)
                for entry in l_caps.entries:
                    self.assertIsInstance(entry.device_arch, str)
                bad_dev_intent = DeploymentIntent(
                    deployment_id="dep-baddev",
                    alias="baddev",
                    engine_id="llamacpp",
                    model_id=mdl.id,
                    device_pool=("0000:ff:ff.0",),
                )
                l_plan = llama.estimate_resources(bad_dev_intent, mdl, host)
                l_spec = llama.validate_and_render(bad_dev_intent, mdl, l_plan, l_inst, host)
                self.assertFalse(l_spec.valid)
                self.assertIn("unknown_device", {i.code for i in l_spec.issues})

                # Radiance renders ngram_placement and host_embeddings rather than dropping them
                rad = reg.get("radiance")
                r_inst = rad.probe_installation(host)
                r_intent = DeploymentIntent(
                    deployment_id="dep-radopts",
                    alias="radopts",
                    engine_id="radiance",
                    model_id=mdl.id,
                    device_pool=("0000:c3:00.0",),
                    extra_options={"ngram_placement": "/run/radiance-ngram", "host_embeddings": True},
                )
                r_plan = rad.estimate_resources(r_intent, mdl, host)
                r_spec = rad.validate_and_render(r_intent, mdl, r_plan, r_inst, host)
                self.assertIn("ngram-placement: /run/radiance-ngram", r_spec.config_files["radiance.yaml"])
                self.assertIn("host-embeddings: true", r_spec.config_files["radiance.yaml"])
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)

    def test_smooth_radiance_home_layout_and_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rad_bin = t / "opt/radiance/bin/radiance"
            rad_bin.parent.mkdir(parents=True, exist_ok=True)
            rad_bin.write_text("#!/bin/sh\necho smooth-radiance 2.10.1\n", encoding="utf-8")
            rad_bin.chmod(0o755)
            rad_home = t / "opt/radiance/share/radiance"
            (rad_home / "architectures").mkdir(parents=True, exist_ok=True)
            (rad_home / "kernels").mkdir(parents=True, exist_ok=True)
            (rad_home / "architectures/qwen3.so").write_bytes(b"so")
            (rad_home / "kernels/libr3d.so").write_bytes(b"so")
            (rad_home / "kernels/libv20.so").write_bytes(b"so")
            (rad_home / "kernels/libavx.so").write_bytes(b"so")

            host = self._dual_xtx_plus_mi50_host(t, therock=True)
            adapter = RadianceAdapter(
                binary_path=rad_bin,
                lib_dir=t / "missing-lib-dir",
                deployments_etc_dir=t / "etc",
            )
            install = adapter.probe_installation(host)
            self.assertTrue(install.installed)
            self.assertEqual(install.details["provider"], "smooth-radiance")
            self.assertTrue(install.details["native_banks_supported"])
            self.assertTrue(install.details["load_workers_supported"])
            self.assertEqual(install.details["radiance_home"], str(rad_home))
            self.assertIn("qwen3.so", install.plugins["arch"])
            self.assertIn("libr3d.so", install.plugins["kernels"])
            self.assertIn("libv20.so", install.plugins["kernels"])

            model = ModelRecord(
                id="qwen4-35b-q8",
                name="Qwen4 35B Q8",
                format="rad",
                local_path=str(t / "qwen4.rad"),
                size_bytes=20 * 1024**3,
                metadata={"quantization": "q8_0"},
            )
            intent = DeploymentIntent(
                deployment_id="dep-smooth-rad",
                alias="qwen4",
                engine_id="radiance",
                model_id=model.id,
                device_pool=("0000:c3:00.0", "0000:c4:00.0"),
                extra_options={"load_workers": 16},
            )
            plan = adapter.estimate_resources(intent, model, host)
            spec = adapter.validate_and_render(intent, model, plan, install, host)
            self.assertTrue(spec.valid, msg=str(spec.issues))
            self.assertEqual(spec.env.get("RADIANCE_HOME"), str(rad_home))
            self.assertEqual(spec.env.get("ROCM_PATH"), str(host.therock_root))
            self.assertIn("load-workers: 16", spec.config_files["radiance.yaml"])

    def test_llamacpp_device_pinning_threads_moe_options_and_vulkan_dpm(self) -> None:
        from smoothllm.adapters import choose_llamacpp_threads, plan_rad_tune_command

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Mock Intel hybrid P+E sysfs (16 P-core logical CPUs + 12 E-cores)
            (t / "sys/devices/cpu_core").mkdir(parents=True)
            (t / "sys/devices/cpu_atom").mkdir(parents=True)
            (t / "sys/devices/cpu_core/cpus").write_text("0-15\n", encoding="utf-8")
            (t / "sys/devices/cpu_atom/cpus").write_text("16-27\n", encoding="utf-8")
            ht, htb = choose_llamacpp_threads(root=t, gpu_offloaded=False)
            self.assertEqual((ht, htb), (16, 16))

            bin_path = t / "llama-server"
            bin_path.write_text("#!/bin/sh\necho b1\n", encoding="utf-8")
            pdir = t / "plugins"
            pdir.mkdir()
            (pdir / "libggml-hip.so").write_bytes(b"so")
            (pdir / "libggml-vulkan.so").write_bytes(b"so")
            (pdir / "libggml-cuda.so").write_bytes(b"so")

            host = self._dual_xtx_plus_mi50_host(t, therock=True)
            adapter = LlamaCppAdapter(binary_path=bin_path, plugin_dir=pdir, slots_root=t / "slots")
            install = adapter.probe_installation(host)
            model = ModelRecord(
                id="mdl-moe",
                name="Qwen4 35B",
                local_path=str(t / "qwen4.gguf"),
                size_bytes=20 * 1024**3,
                format="gguf",
            )

            # Single AMD GPU pinned to second card (index 1) on HIP
            hip_intent = DeploymentIntent(
                deployment_id="dep-hip-card1",
                alias="moe-card1",
                engine_id="llamacpp",
                model_id=model.id,
                device_pool=("0000:c4:00.0",),
                backend="hip",
                extra_options={
                    "n_cpu_moe": 8,
                    "batch_size": 2048,
                    "ubatch_size": 512,
                    "cache_reuse": 256,
                    "cont_batching": True,
                    "replica_group": "moe-pool",
                },
            )
            plan = adapter.estimate_resources(hip_intent, model, host)
            spec = adapter.validate_and_render(hip_intent, model, plan, install, host)
            self.assertTrue(spec.valid, msg=str(spec.issues))
            self.assertEqual(spec.env.get("HIP_VISIBLE_DEVICES"), "1")
            self.assertEqual(spec.env.get("ROCR_VISIBLE_DEVICES"), "1")
            self.assertEqual(spec.env.get("MALLOC_ARENA_MAX"), "2")
            self.assertEqual(spec.env.get("GPU_MAX_ALLOC_PERCENT"), "100")
            self.assertNotIn("HSA_OVERRIDE_GFX_VERSION", spec.env)
            self.assertIn("-ngl", spec.argv)
            self.assertIn("-t", spec.argv)
            self.assertIn("-tb", spec.argv)
            self.assertIn("--n-cpu-moe", spec.argv)
            self.assertIn("--cache-reuse", spec.argv)
            self.assertEqual(spec.effective_config["recommended_dpm_policy"], "compute_auto")
            self.assertEqual(spec.effective_config["replica_group"], "moe-pool")

            # Dual AMD GPU Vulkan layer-split recommends layer_split_high (+59% measured win)
            vk_intent = DeploymentIntent(
                deployment_id="dep-vk-dual",
                alias="moe-vk",
                engine_id="llamacpp",
                model_id=model.id,
                device_pool=("0000:c3:00.0", "0000:c4:00.0"),
                backend="vulkan",
                extra_options={"split_mode": "layer", "tensor_split": [1, 1]},
            )
            vk_spec = adapter.validate_and_render(vk_intent, model, plan, install, host)
            self.assertTrue(vk_spec.valid, msg=str(vk_spec.issues))
            self.assertEqual(vk_spec.env.get("GGML_VK_VISIBLE_DEVICES"), "0,1")
            self.assertIn("-sm", vk_spec.argv)
            self.assertIn("-ts", vk_spec.argv)
            self.assertEqual(vk_spec.effective_config["recommended_dpm_policy"], "layer_split_high")

            # Invalid split_mode and missing draft model must be rejected
            bad = DeploymentIntent(
                deployment_id="dep-bad-sm",
                alias="bad-sm",
                engine_id="llamacpp",
                model_id=model.id,
                device_pool=("0000:c3:00.0",),
                speculative_method="draft",
                extra_options={"split_mode": "bogus", "tensor_split": "-1,2"},
            )
            bad_spec = adapter.validate_and_render(bad, model, plan, install, host)
            self.assertFalse(bad_spec.valid)
            codes = {i.code for i in bad_spec.issues}
            self.assertIn("invalid_option_value", codes)
            self.assertIn("missing_draft_model", codes)

            # plan_rad_tune_command scopes TheRock without HSA spoofing
            rt_plan = plan_rad_tune_command(
                arch="gfx1100",
                tune_dir=t / "tune",
                therock_root=host.therock_root,
            )
            self.assertEqual(rt_plan["arch"], "gfx1100")
            self.assertTrue(rt_plan["output_db"].endswith("gfx1100.db"))
            self.assertEqual(rt_plan["env"].get("ROCM_PATH"), str(host.therock_root))
            self.assertNotIn("HSA_OVERRIDE_GFX_VERSION", rt_plan["env"])



    def test_smoothinfer_adapter_7_formats_hetero_npu_uds_and_3slot_bridge(self) -> None:
        from smoothllm.adapters.smoothinfer import SmoothinferAdapter
        from smoothllm.hostctl import validate_apt_package, validate_unit_name
        from smoothllm.models import _detect_format_and_files

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            si_bin = t / "bin/smoothinfer"
            si_bin.parent.mkdir(parents=True)
            si_bin.write_text("#!/bin/sh\necho Smoothinfer 0.1.0\n", encoding="utf-8")
            si_bin.chmod(0o755)
            backends_dir = t / "backends"
            backends_dir.mkdir(parents=True)
            for so in ("libsi_hip.so", "libsi_vulkan.so", "libsi_xdna.so"):
                (backends_dir / so).write_bytes(b"\x7fELF" + b"\x00" * 16)
            (backends_dir / "xdna_kernels/npu1").mkdir(parents=True)
            therock = t / "therock"
            therock.mkdir()

            host = HostInventory(
                devices=(
                    HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * 1024**3, 23 * 1024**3),
                    HostDevice("0000:c4:00.0", "amd", "gfx906", "MI50", 32 * 1024**3, 31 * 1024**3),
                ),
                total_ram_bytes=256 * 1024**3,
                available_ram_bytes=200 * 1024**3,
                therock_root=therock,
                aimee_native_installed=True,
                aimee_native_binary=Path("/usr/bin/aimee-native"),
            )
            adapter = SmoothinferAdapter(
                binary_path=si_bin,
                backends_dir=backends_dir,
                run_dir=t / "run",
            )
            install = adapter.probe_installation(host)
            self.assertTrue(install.installed)
            self.assertIn("hip", install.backends)
            self.assertIn("vulkan", install.backends)
            self.assertIn("xdna", install.backends)
            self.assertTrue(install.details["xdna_kernels_present"])

            caps = adapter.describe_capabilities(install, host)
            self.assertEqual(caps.aimee_native_subcommand, "serve-smoothinfer")
            feats = {e.feature for e in caps.entries}
            self.assertIn("hip_graph_2stream_overlap", feats)
            self.assertIn("xdna_npu_hybrid_dmabuf", feats)
            self.assertIn("hetero_tp_pp_auto_parallel", feats)
            self.assertIn("aimee_native_3slot", feats)

            # Universal 7-format zero-conversion model support + ModelLibrary format detection
            for fmt, ext in (
                ("gguf", ".gguf"),
                ("safetensors", ".safetensors"),
                ("rad", ".rad"),
                ("basalt", ".basalt"),
                ("strata", ".strata"),
                ("onnx", ".onnx"),
                ("pytorch", ".pt"),
            ):
                fpath = t / f"sample{ext}"
                fpath.write_bytes(b"placeholder")
                detected_fmt, _, _ = _detect_format_and_files(fpath)
                self.assertEqual(detected_fmt, fmt)
                mdl = ModelRecord(
                    id=f"mdl-{fmt}",
                    name=f"Model {fmt}",
                    architecture="qwen4exp",
                    local_path=str(fpath),
                    size_bytes=18 * 1024**3,
                    format=fmt,
                    metadata={"num_hidden_layers": 40, "num_key_value_heads": 8, "head_dim": 128, "num_local_experts": 128, "has_gated_deltanet": True},
                )
                compat = adapter.inspect_model(mdl, install, host)
                self.assertTrue(compat.compatible, fmt)
                self.assertFalse(compat.requires_conversion, fmt)

            # Mixed-ISA AMD + NVFP4 KV + NPU hybrid + UDS + auto MTP + true 3-slot serve-smoothinfer bridge
            qwen4 = ModelRecord(
                id="mdl-qwen4",
                name="Qwen4 35B A3B",
                architecture="qwen4exp",
                local_path=str(t / "qwen4.gguf"),
                size_bytes=20 * 1024**3,
                format="gguf",
                metadata={"num_hidden_layers": 40, "num_key_value_heads": 8, "head_dim": 128, "num_local_experts": 128, "has_gated_deltanet": True},
            )
            intent = DeploymentIntent(
                deployment_id="dep-si-1",
                alias="qwen4-si",
                engine_id="smoothinfer",
                model_id=qwen4.id,
                device_pool=("0000:c3:00.0", "0000:c4:00.0"),
                max_tokens_per_seq=32768,
                max_num_seqs=1,
                kv_cache_dtype="nvfp4",
                listen_port=8000,
                extra_options={"npu_hybrid": True},
            )
            plan = adapter.estimate_resources(intent, qwen4, host)
            spec = adapter.validate_and_render(intent, qwen4, plan, install, host)
            self.assertTrue(spec.valid, spec.issues)
            self.assertIn("--devices-use", spec.argv)
            self.assertIn("hip:0,hip:1", spec.argv)
            self.assertIn("--auto-parallel", spec.argv)
            self.assertIn("--kv-dtype", spec.argv)
            self.assertIn("nvfp4", spec.argv)
            self.assertIn("--unix-socket", spec.argv)
            self.assertIn(str(t / "run/smoothinfer-dep-si-1.sock"), spec.argv)
            self.assertIn("--npu-hybrid", spec.argv)
            self.assertIn("--mtp", spec.argv)
            self.assertIn("3", spec.argv)
            self.assertEqual(spec.env.get("ROCM_PATH"), str(therock))
            self.assertEqual(spec.env.get("MALLOC_ARENA_MAX"), "2")
            self.assertEqual(spec.env.get("OMP_PROC_BIND"), "spread")
            self.assertNotIn("HSA_OVERRIDE_GFX_VERSION", spec.env)

            bridge = spec.aimee_native_bridge
            self.assertIsNotNone(bridge)
            assert bridge is not None
            self.assertTrue(bridge["three_slot_banks"])
            self.assertIn("serve-smoothinfer", bridge["argv"])
            self.assertIn("--smoothinfer-url", bridge["argv"])
            self.assertIn("http://127.0.0.1:8000", bridge["argv"])
            self.assertIn("127.0.0.1:8001", bridge["argv"])
            self.assertNotIn("--upstream-url", bridge["argv"])

            # hostctl allowlists Smoothinfer packages and units
            self.assertEqual(validate_apt_package("smoothllm-backend-smoothinfer"), "smoothllm-backend-smoothinfer")
            self.assertEqual(validate_apt_package("smoothllm-backend-smoothinfer-hip"), "smoothllm-backend-smoothinfer-hip")
            self.assertEqual(validate_apt_package("smoothllm-backend-smoothinfer-xdna"), "smoothllm-backend-smoothinfer-xdna")
            self.assertEqual(validate_unit_name("smoothinfer.service"), "smoothinfer.service")
            self.assertEqual(validate_unit_name("aimee-native-smoothinfer.service"), "aimee-native-smoothinfer.service")


if __name__ == "__main__":
    unittest.main()
