"""Tests for M3 model/artifact lifecycle, M4 scheduler/admission/schedules, and sleep/wake integration."""

from __future__ import annotations

import json
import struct
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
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
)
from smoothllm.models import ModelLibrary, validate_download_uri
from smoothllm.power import (
    PowerConfig,
    evaluate_sleep_eligibility,
    order_services_for_suspend,
)
from smoothllm.scheduler import (
    DeploymentScheduler,
    compute_sleep_inhibition,
    evaluate_admission,
    evaluate_schedule_window,
    write_sleep_inhibit_state,
)
from smoothllm.state import StateStore


def _write_gguf(path: Path, arch: str = "gemma4", name: str = "gemma4-e4b") -> None:
    kv = {
        "general.architecture": (8, arch),
        "general.name": (8, name),
        f"{arch}.block_count": (4, 42),
        f"{arch}.embedding_length": (4, 2560),
        f"{arch}.attention.head_count": (4, 8),
        f"{arch}.attention.head_count_kv": (4, 4),
        f"{arch}.attention.key_length": (4, 256),
    }
    with path.open("wb") as handle:
        handle.write(b"GGUF")
        handle.write(struct.pack("<IQQ", 3, 0, len(kv)))
        for k, (vt, v) in kv.items():
            kb = k.encode("utf-8")
            handle.write(struct.pack("<Q", len(kb)))
            handle.write(kb)
            handle.write(struct.pack("<I", vt))
            if vt == 8:
                vb = str(v).encode("utf-8")
                handle.write(struct.pack("<Q", len(vb)))
                handle.write(vb)
            else:
                handle.write(struct.pack("<I", int(v)))


class TestModelLibrary(unittest.TestCase):
    def test_local_import_artifact_cache_protection_and_reclaim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            store = StateStore(t / "state.db")
            lib = ModelLibrary(store, models_root=t / "models", artifacts_root=t / "artifacts")

            gguf = t / "gemma4-e4b.gguf"
            _write_gguf(gguf)
            model = lib.import_local(gguf, name="Gemma4 E4B")
            self.assertEqual(model["aimee_native_adapter_id"], "gemma4-e4b")
            self.assertEqual(model["metadata"]["format"], "gguf")
            self.assertIn("gemma4-e4b.gguf", model["sha256_manifest"])

            # Re-importing same file produces identical content-addressed ID
            model2 = lib.import_local(gguf, name="Gemma4 E4B")
            self.assertEqual(model["id"], model2["id"])

            # Prepare derived artifact + cache hit
            prep1 = lib.prepare_artifact(model["id"], engine="radiance", quantization="q8_0", target_arch="gfx1100")
            self.assertFalse(prep1["cached"])
            self.assertEqual(prep1["operation"]["state"], "succeeded")

            prep2 = lib.prepare_artifact(model["id"], engine="radiance", quantization="q8_0", target_arch="gfx1100")
            self.assertTrue(prep2["cached"])
            self.assertEqual(prep1["artifact"]["id"], prep2["artifact"]["id"])

            # Protect model referenced by deployment
            dep = store.save_deployment(
                alias="g4",
                model_id=model["id"],
                engine="llamacpp",
                config={},
                device_pool=["0000:c3:00.0"],
            )
            with self.assertRaises(ValueError):
                lib.delete_model(model["id"])

            # Reclaim unreferenced artifact
            preview = lib.preview_reclaim()
            self.assertEqual(preview["reclaimable_count"], 1)
            rec = lib.reclaim_unused_artifacts(dry_run=False)
            self.assertEqual(rec["removed_count"], 1)
            self.assertEqual(store.list_artifacts(), [])

            # Delete deployment then model
            store.delete_deployment(dep["id"])
            self.assertTrue(lib.delete_model(model["id"])["deleted"])

    def test_resumable_download_and_token_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            payload_file = t / "src.gguf"
            _write_gguf(payload_file)
            payload_bytes = payload_file.read_bytes()
            seen_auth: list[str | None] = []

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                    return

                def do_GET(self) -> None:  # noqa: N802
                    seen_auth.append(self.headers.get("Authorization"))
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        start = int(rng.split("=")[1].split("-")[0])
                        part = payload_bytes[start:]
                        self.send_response(206)
                        self.send_header("Content-Length", str(len(part)))
                        self.end_headers()
                        self.wfile.write(part)
                    else:
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(payload_bytes)))
                        self.end_headers()
                        self.wfile.write(payload_bytes)

            srv = HTTPServer(("127.0.0.1", 0), Handler)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                store = StateStore(t / "state.db")
                lib = ModelLibrary(store, models_root=t / "models", artifacts_root=t / "artifacts")
                # Seed partial download to test HTTP Range resume
                dl_dir = t / "models/downloads"
                dl_dir.mkdir(parents=True)
                (dl_dir / ".gemma4.gguf.part").write_bytes(payload_bytes[:16])

                url = f"http://127.0.0.1:{srv.server_address[1]}/gemma4.gguf"
                res = lib.download_model(url, name="Resumed Gemma4", hf_token="hf_super_secret_token")
                self.assertEqual(res["operation"]["state"], "succeeded")
                self.assertEqual(res["model"]["size_bytes"], len(payload_bytes))
                self.assertEqual(seen_auth, ["Bearer hf_super_secret_token"])

                # Secret must NEVER appear in SQLite operations or models tables
                op_json = json.dumps(res["operation"])
                mdl_json = json.dumps(res["model"])
                self.assertNotIn("hf_super_secret_token", op_json)
                self.assertNotIn("hf_super_secret_token", mdl_json)
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=2)

        with self.assertRaises(ValueError):
            validate_download_uri("file:///etc/passwd")
        with self.assertRaises(ValueError):
            validate_download_uri("https://example.com/../etc/passwd")


class TestSchedulerAndPowerIntegration(unittest.TestCase):
    def test_per_device_admission_rejects_fragmented_vram_and_unknown_vram(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            store = StateStore(t / "state.db")
            reg = create_default_registry(
                llamacpp=LlamaCppAdapter(binary_path=t / "llama-server", plugin_dir=t / "lp"),
                radiance=RadianceAdapter(binary_path=t / "radiance", lib_dir=t / "rl"),
                strata=StrataAdapter(lib_dir=t / "sl", control_binary=t / "strata-control"),
            )
            sched = DeploymentScheduler(store, reg, sleep_inhibit_path=t / "sleep-inhibit.json")

            # Host has 2x 24 GiB AMD GPUs + 1 Intel GPU with unknown VRAM (None)
            host = HostInventory(
                devices=(
                    HostDevice("0000:c3:00.0", "amd", "gfx1100", "XTX 0", 24 * 1024**3, 24 * 1024**3),
                    HostDevice("0000:c4:00.0", "amd", "gfx1100", "XTX 1", 24 * 1024**3, 24 * 1024**3),
                    HostDevice("0000:00:02.0", "intel", "rpl-s", "UHD 770", None, None, None),
                ),
                total_ram_bytes=256 * 1024**3,
                available_ram_bytes=200 * 1024**3,
                aimee_native_installed=True,
            )

            # Register two models
            m1 = store.upsert_model(
                {
                    "id": "mdl-primary",
                    "name": "Gemma4 12B",
                    "architecture": "gemma4",
                    "size_bytes": 16 * 1024**3,
                    "metadata": {
                        "format": "gguf",
                        "aimee_native_adapter_id": "gemma4-12b",
                        "num_hidden_layers": 48,
                        "num_key_value_heads": 8,
                        "head_dim": 256,
                    },
                }
            )
            dep1 = store.save_deployment(
                deployment_id="dep-primary",
                alias="primary",
                model_id=m1["id"],
                engine="llamacpp",
                config={
                    "max_tokens_per_seq": 4096,
                    "max_num_seqs": 1,
                    "kv_cache_dtype": "q8_0",
                    "aimee_native": {"enabled": True},
                },
                device_pool=["0000:c3:00.0"],
                priority=40,
                wake_policy="restore_on_wake",
            )
            start1 = sched.start_deployment(dep1["id"], host, actor="tester")
            self.assertTrue(start1["ok"], msg=str(start1))

            # Second deployment wants 16 GiB on 0000:c3:00.0: aggregate host VRAM is > 24 GiB,
            # but per-device free on c3:00.0 is < 8 GiB -> MUST reject with structured conflict!
            dep2 = store.save_deployment(
                deployment_id="dep-conflict",
                alias="conflict",
                model_id=m1["id"],
                engine="llamacpp",
                config={"max_tokens_per_seq": 4096, "max_num_seqs": 1, "kv_cache_dtype": "q8_0"},
                device_pool=["0000:c3:00.0"],
                priority=80,
            )
            start2 = sched.start_deployment(dep2["id"], host, actor="tester")
            self.assertFalse(start2["ok"])
            self.assertFalse(start2["admission"]["admitted"])
            self.assertEqual(start2["admission"]["bottlenecks"][0]["device_id"], "0000:c3:00.0")
            self.assertEqual(start2["admission"]["blocking_deployments"][0]["alias"], "primary")

            # Unknown VRAM device (Intel UHD 770) MUST be rejected conservatively
            intel_intent = DeploymentIntent(
                deployment_id="dep-intel",
                alias="intel",
                engine_id="llamacpp",
                model_id=m1["id"],
                device_pool=("0000:00:02.0",),
            )
            prev_intel = sched.preview_deployment(intel_intent, ModelRecord.from_dict(m1), host)
            self.assertFalse(prev_intel["admission"]["admitted"])
            self.assertEqual(prev_intel["admission"]["bottlenecks"][0]["reason"], "unknown_vram_telemetry")

            # Stop orders aimee-native bridge BEFORE engine unit
            stop1 = sched.stop_deployment(dep1["id"], drain=True, actor="tester")
            self.assertTrue(stop1["ok"])
            self.assertEqual(
                stop1["stop_order"],
                ["smoothllm-aimee-native@dep-primary.service", "smoothllm-deploy@dep-primary.service"],
            )

    def test_schedule_timezone_dst_and_sleep_inhibition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            root = t / "root"
            store = StateStore(t / "state.db")
            m = store.upsert_model({"id": "mdl-1", "name": "M1"})
            dep = store.save_deployment(
                deployment_id="dep-1",
                alias="m1",
                model_id=m["id"],
                engine="llamacpp",
                config={"aimee_native": {"enabled": True}},
                device_pool=["0000:c3:00.0"],
                wake_policy="restore_on_wake",
            )
            store.update_deployment_runtime(
                dep["id"],
                readiness="ready",
                systemd_unit="smoothllm-deploy@dep-1.service",
                aimee_native_unit="smoothllm-aimee-native@dep-1.service",
            )
            sched = store.save_schedule(
                deployment_id=dep["id"],
                kind="window",
                spec={"start": "09:00", "end": "17:00", "days": [0, 1, 2, 3, 4]},
                timezone_name="Europe/Amsterdam",
                missed_event_policy="run_once_if_within_window",
            )
            # 08:57 CET (winter UTC+1) -> 07:57 UTC: 3 minutes before 09:00 -> imminent!
            now_before = datetime(2026, 12, 17, 7, 57, tzinfo=timezone.utc)
            ev = evaluate_schedule_window(sched, now_utc=now_before, lead_margin_s=300)
            self.assertTrue(ev["imminent"])
            self.assertFalse(ev["in_window"])

            inhibit = compute_sleep_inhibition(store, now_utc=now_before, lead_margin_s=300)
            self.assertTrue(inhibit["inhibited"])
            self.assertEqual(
                inhibit["stop_order_before_sleep"],
                ["smoothllm-aimee-native@dep-1.service", "smoothllm-deploy@dep-1.service"],
            )
            self.assertEqual(
                inhibit["restore_order_on_wake"],
                ["smoothllm-deploy@dep-1.service", "smoothllm-aimee-native@dep-1.service"],
            )
            write_sleep_inhibit_state(inhibit, root / "run/smoothllm/sleep-inhibit.json")

            elig = evaluate_sleep_eligibility(
                PowerConfig(require_wol_armed=False, watched_tcp_ports=[]),
                {"load": {"load_1m": 0.0}, "cpu": {"logical_cpus": 8}, "gpus": {"drm_devices": []}},
                {"sleep": {"suspend_supported": True, "sleep_inhibitors": []}, "wol_ready": True},
                root=root,
            )
            self.assertFalse(elig["eligible"])
            self.assertTrue(any("managed sleep inhibitor" in b for b in elig["blockers"]))

        # Verify bridge-before-engine ordering helper
        ordered = order_services_for_suspend(
            ["radiance.service", "smoothllm-deploy@a.service", "aimee-native-radiance.service", "smoothllm-aimee-native@a.service"]
        )
        self.assertEqual(
            ordered,
            [
                "aimee-native-radiance.service",
                "smoothllm-aimee-native@a.service",
                "radiance.service",
                "smoothllm-deploy@a.service",
            ],
        )


    def test_validate_download_uri_honors_revision_and_scheduler_writes_env_via_hostctl(self) -> None:
        from smoothllm.models import validate_download_uri

        url, fname = validate_download_uri("hf://org/qwen4-35b-a3b/model.gguf", revision="abc1234")
        self.assertEqual(url, "https://huggingface.co/org/qwen4-35b-a3b/resolve/abc1234/model.gguf")
        self.assertEqual(fname, "model.gguf")
        with self.assertRaises(ValueError):
            validate_download_uri("hf://org/repo/model.gguf", revision="../bad")

        calls: list[dict] = []

        class _FakeHostCtl:
            def is_available(self) -> bool:
                return True

            def call(self, payload: dict) -> dict:
                calls.append(payload)
                return {"ok": True}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root / "state.db")
            gguf = root / "gemma4-e4b.gguf"
            gguf.write_bytes(b"GGUF" + b"\x00" * 64)
            lib = ModelLibrary(store, models_root=root / "m", artifacts_root=root / "a")
            mdl = lib.import_local(
                gguf,
                name="gemma4-e4b",
                extra_metadata={
                    "architecture": "gemma4",
                    "num_hidden_layers": 42,
                    "hidden_size": 2560,
                    "aimee_native_default_policy": {"enabled": True, "store": "all"},
                },
            )
            self.assertEqual(mdl["aimee_native_adapter_id"], "gemma4-e4b")
            host = HostInventory(
                total_ram_bytes=64 * (1024 ** 3),
                available_ram_bytes=56 * (1024 ** 3),
                devices=(
                    HostDevice(
                        device_id="0000:c3:00.0",
                        vendor="amd",
                        arch="gfx1100",
                        name="RX 7900 XTX",
                        total_vram_bytes=24 * (1024 ** 3),
                        free_vram_bytes=23 * (1024 ** 3),
                    ),
                ),
                aimee_native_installed=True,
                staging_free_disk_bytes=200 * (1024 ** 3),
            )
            dep = store.save_deployment(
                deployment_id="dep-llama-env",
                alias="gemma4",
                model_id=mdl["id"],
                engine="llamacpp",
                config={
                    "max_tokens_per_seq": 4096,
                    "max_num_seqs": 2,
                    "kv_cache_dtype": "q8_0",
                    "listen_port": 8081,
                },
                device_pool=["0000:c3:00.0"],
            )
            sched = DeploymentScheduler(store, create_default_registry(), hostctl=_FakeHostCtl())  # type: ignore[arg-type]
            res = sched.start_deployment(dep["id"], host, actor="test")
            self.assertTrue(res["ok"])
            self.assertEqual(calls[0]["action"], "write_deployment_spec")
            self.assertTrue(calls[0]["argv"])
            self.assertTrue(calls[0]["aimee_native"]["enabled"])
            self.assertEqual(calls[1]["action"], "systemctl")
            self.assertEqual(calls[1]["unit"], "smoothllm-deploy@dep-llama-env.service")
            self.assertEqual(calls[2]["action"], "systemctl")
            self.assertEqual(calls[2]["unit"], "smoothllm-aimee-native@dep-llama-env.service")

            # If bridge start fails, deployment must surface degraded aimee_native_health (never false ready)
            sched.stop_deployment(dep["id"], actor="test")

            class _FailBridgeHostCtl:
                def is_available(self) -> bool:
                    return True

                def call(self, payload: dict[str, object]) -> dict[str, object]:
                    if payload.get("action") == "systemctl" and str(payload.get("unit", "")).startswith(
                        "smoothllm-aimee-native@"
                    ):
                        return {"ok": False, "returncode": 1, "stderr": "mTLS profile missing"}
                    return {"ok": True}

            sched_fail = DeploymentScheduler(store, create_default_registry(), hostctl=_FailBridgeHostCtl())  # type: ignore[arg-type]
            res_deg = sched_fail.start_deployment(dep["id"], host, actor="test")
            self.assertTrue(res_deg["ok"])
            self.assertEqual(res_deg["deployment"]["runtime"]["aimee_native_health"], "degraded")
            self.assertIn("mTLS profile missing", res_deg["deployment"]["runtime"]["last_error"])


    def test_mutex_group_conflict_queue_if_blocked_priority_reconcile_and_restart_logs(self) -> None:
        gib = 1024 ** 3
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root / "state.db")
            host = HostInventory(
                devices=(HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * gib, 24 * gib),),
                total_ram_bytes=64 * gib,
                available_ram_bytes=56 * gib,
                aimee_native_installed=True,
            )
            mfile = root / "gemma4-e4b.gguf"
            _write_gguf(mfile, name="gemma4-e4b")
            lib = ModelLibrary(store, models_root=root / "models", artifacts_root=root / "artifacts")
            mdl = lib.import_local(mfile, name="Gemma4 E4B")

            llama_bin = root / "llama-server"
            llama_bin.write_text("#!/bin/sh\necho 1.2.0\n", encoding="utf-8")
            llama_bin.chmod(0o755)
            pdir = root / "lplugins"
            pdir.mkdir()
            (pdir / "libggml-hip.so").write_bytes(b"so")

            reg = create_default_registry(
                llamacpp=LlamaCppAdapter(binary_path=llama_bin, plugin_dir=pdir, slots_root=root / "slots"),
            )
            sched = DeploymentScheduler(store, reg)

            dep1 = store.save_deployment(
                alias="primary-a",
                model_id=mdl["id"],
                engine="llamacpp",
                config={"max_tokens_per_seq": 4096, "max_num_seqs": 1, "kv_cache_dtype": "q8_0", "listen_port": 8081},
                device_pool=["0000:c3:00.0"],
                priority=50,
                mutex_group="primary-slot",
            )
            dep2 = store.save_deployment(
                alias="primary-b",
                model_id=mdl["id"],
                engine="llamacpp",
                config={"max_tokens_per_seq": 4096, "max_num_seqs": 1, "kv_cache_dtype": "q8_0", "listen_port": 8082},
                device_pool=["0000:c3:00.0"],
                priority=90,
                mutex_group="primary-slot",
            )

            # Start dep1 -> admitted
            r1 = sched.start_deployment(dep1["id"], host)
            self.assertTrue(r1["ok"])

            # Start dep2 with same mutex_group and queue_if_blocked=True -> queued instead of oversubscribing
            r2 = sched.start_deployment(dep2["id"], host, queue_if_blocked=True)
            self.assertFalse(r2["ok"])
            self.assertTrue(r2["queued"])
            self.assertTrue(any(b["reason"] == "mutex_group_conflict" for b in r2["admission"]["bottlenecks"]))
            self.assertEqual(store.get_deployment(dep2["id"])["desired_state"], "queued")

            # Stop dep1 -> reconcile_schedules automatically admits queued high-priority dep2
            sched.stop_deployment(dep1["id"], drain=True)
            rec = sched.reconcile_schedules(host)
            self.assertTrue(any(a["deployment_id"] == dep2["id"] and a["started"] for a in rec["actions"]))
            self.assertEqual(store.get_deployment(dep2["id"])["runtime"]["readiness"], "ready")

            # Restart and logs retrieval
            rst = sched.restart_deployment(dep2["id"], host)
            self.assertTrue(rst["ok"])
            logs = sched.get_deployment_logs(dep2["id"], lines=20)
            self.assertTrue(logs["redacted"])
            self.assertIn(f"smoothllm-deploy@{dep2['id']}.service", logs["logs"])


if __name__ == "__main__":
    unittest.main()
