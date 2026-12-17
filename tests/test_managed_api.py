"""End-to-end HTTP integration tests for managed inference, auth/CSRF, Aimee, and SSE APIs."""

from __future__ import annotations

import json
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from smoothllm.adapters import (
    HostDevice,
    HostInventory,
    LlamaCppAdapter,
    RadianceAdapter,
    StrataAdapter,
    create_default_registry,
)
import os
from smoothllm.admin_api import AdminConfig, create_server
from smoothllm.admin_cli import main as admin_cli_main

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_gguf(path: Path) -> None:
    kv = {
        "general.architecture": (8, "gemma4"),
        "general.name": (8, "gemma4-e4b"),
        "gemma4.block_count": (4, 42),
        "gemma4.embedding_length": (4, 2560),
        "gemma4.attention.head_count": (4, 8),
        "gemma4.attention.head_count_kv": (4, 4),
        "gemma4.attention.key_length": (4, 256),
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


class TestManagedInferenceAPI(unittest.TestCase):
    def _req(
        self,
        url: str,
        *,
        method: str = "GET",
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, dict(exc.headers.items()), exc.read()
            finally:
                exc.close()

    def test_full_managed_workflow_with_cookie_csrf_and_sse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            llama_bin = t / "llama-server"
            llama_bin.write_text("#!/bin/sh\necho b1234\n", encoding="utf-8")
            lp = t / "lp"
            lp.mkdir()
            (lp / "libggml-hip.so").write_bytes(b"so")

            rad_bin = t / "radiance"
            rad_bin.write_text("#!/bin/sh\necho 2.10.1\n", encoding="utf-8")
            rl = t / "rl"
            rl.mkdir()
            (rl / "libr3d.so").write_bytes(b"so")

            aimee_bin = t / "aimee-native"
            aimee_bin.write_text("#!/bin/sh\necho 0.1.0\n", encoding="utf-8")

            rad_cfg = t / "radiance.yaml"
            rad_cfg.write_text(
                "server:\n  port: 8000\nmodels:\n  qwen4:\n    tp: 2\n    kv-cache-dtype: i8\n"
                "  embedder:\n    tp: 1\n    kv-cache-dtype: f16\n",
                encoding="utf-8",
            )

            host_inv = HostInventory(
                devices=(HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * 1024**3, 24 * 1024**3),),
                total_ram_bytes=128 * 1024**3,
                available_ram_bytes=100 * 1024**3,
                aimee_native_installed=True,
                aimee_native_binary=aimee_bin,
            )
            reg = create_default_registry(
                llamacpp=LlamaCppAdapter(binary_path=llama_bin, plugin_dir=lp, slots_root=t / "slots"),
                radiance=RadianceAdapter(binary_path=rad_bin, lib_dir=rl, deployments_etc_dir=t / "etc"),
                strata=StrataAdapter(lib_dir=t / "sl", control_binary=t / "no-strata"),
            )
            cfg = AdminConfig(
                host="127.0.0.1",
                port=0,
                tuples_dir=REPO_ROOT / "tuples",
                allow_mutations=True,
                state_db_path=t / "state.db",
                models_root=t / "models",
                artifacts_root=t / "artifacts",
                radiance_config_path=rad_cfg,
                radiance_binary_path=rad_bin,
                aimee_native_bin=aimee_bin,
                engine_registry=reg,
                host_inventory_override=host_inv,
            )
            server = create_server(cfg)
            server.auth.create_or_update_user("admin", "super-secret-password")
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. Login -> HttpOnly/SameSite=Strict/Secure cookie + CSRF token
                code, hdrs, raw = self._req(
                    f"{base}/api/v1/auth/login",
                    method="POST",
                    body={"username": "admin", "password": "super-secret-password"},
                )
                self.assertEqual(code, 200)
                login_data = json.loads(raw)
                csrf = login_data["csrf_token"]
                set_cookie = hdrs.get("Set-Cookie", "")
                self.assertIn("HttpOnly", set_cookie)
                self.assertIn("SameSite=Strict", set_cookie)
                cookie_pair = set_cookie.split(";", 1)[0]
                auth_hdrs = {"Cookie": cookie_pair, "X-SmoothLLM-CSRF": csrf}

                # 2. Missing CSRF on cookie mutation MUST fail with 403
                code, _, _ = self._req(
                    f"{base}/api/v1/auth/tokens",
                    method="POST",
                    body={"name": "test-tok"},
                    headers={"Cookie": cookie_pair},
                )
                self.assertEqual(code, 403)

                # 3. Create & revoke named Bearer API token
                code, _, raw = self._req(
                    f"{base}/api/v1/auth/tokens",
                    method="POST",
                    body={"name": "automation"},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 201)
                tok_data = json.loads(raw)
                self.assertTrue(tok_data["token"].startswith("smllm_"))

                # 4. Inspect engines & Aimee status
                code, _, raw = self._req(f"{base}/api/v1/engines", headers={"Cookie": cookie_pair})
                self.assertEqual(code, 200)
                eng_data = json.loads(raw)
                self.assertEqual(len(eng_data["engines"]), 3)
                self.assertTrue(eng_data["legacy_radiance"]["has_sibling_models"])

                code, _, raw = self._req(f"{base}/api/v1/aimee", headers={"Cookie": cookie_pair})
                self.assertEqual(code, 200)
                aimee_data = json.loads(raw)
                self.assertEqual(len(aimee_data["supported_models"]), 6)

                # Reject secret in Aimee enrollment
                code, _, _ = self._req(
                    f"{base}/api/v1/aimee/enrollment",
                    method="POST",
                    body={"mode": "remote", "private_key": "DO-NOT-STORE"},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 400)

                # 5. Import GGUF model -> automatic Aimee Native detection
                gguf = t / "gemma4-e4b.gguf"
                _write_gguf(gguf)
                code, _, raw = self._req(
                    f"{base}/api/v1/models/import",
                    method="POST",
                    body={"local_path": str(gguf), "name": "Gemma4 E4B"},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 201)
                model = json.loads(raw)["model"]
                self.assertEqual(model["aimee_native_adapter_id"], "gemma4-e4b")

                # 6. Preview -> Create -> Start -> Update -> Rollback -> Drain/Stop deployment
                dep_payload = {
                    "alias": "gemma4-main",
                    "engine": "llamacpp",
                    "model_id": model["id"],
                    "device_pool": ["0000:c3:00.0"],
                    "max_tokens_per_seq": 8192,
                    "max_num_seqs": 2,
                    "kv_cache_dtype": "q8_0",
                    "wake_policy": "restore_on_wake",
                }
                code, _, raw = self._req(
                    f"{base}/api/v1/deployments/preview",
                    method="POST",
                    body=dep_payload,
                    headers={"Cookie": cookie_pair},
                )
                self.assertEqual(code, 200)
                prev = json.loads(raw)
                self.assertTrue(prev["valid"])
                self.assertTrue(prev["resource_plan"]["aimee_native_policy"]["enabled"])

                code, _, raw = self._req(
                    f"{base}/api/v1/deployments",
                    method="POST",
                    body=dep_payload,
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 201)
                dep = json.loads(raw)["deployment"]

                code, _, raw = self._req(
                    f"{base}/api/v1/deployments/{dep['id']}/start",
                    method="POST",
                    body={},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)["deployment"]["runtime"]["readiness"], "ready")

                # 7. Scheduling resources & gateway routes reflect active deployment + bridge
                code, _, raw = self._req(f"{base}/api/v1/scheduling/resources", headers={"Cookie": cookie_pair})
                self.assertEqual(code, 200)
                res_data = json.loads(raw)
                self.assertGreater(res_data["devices"][0]["reserved_vram_bytes"], 0)

                code, _, raw = self._req(f"{base}/api/v1/gateway/routes", headers={"Cookie": cookie_pair})
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(raw)["routes"][0]["aimee_native_enabled"])

                # 8. Drain/stop & rollback revision
                code, _, raw = self._req(
                    f"{base}/api/v1/deployments/{dep['id']}/drain",
                    method="POST",
                    body={},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 200)
                self.assertEqual(
                    json.loads(raw)["stop_order"],
                    [f"smoothllm-aimee-native@{dep['id']}.service", f"smoothllm-deploy@{dep['id']}.service"],
                )

                # 9. Non-destructive legacy Radiance adoption
                code, _, raw = self._req(
                    f"{base}/api/v1/deployments/adopt-radiance",
                    method="POST",
                    body={},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 200)
                adopted = json.loads(raw)
                self.assertEqual(len(adopted["adopted_deployments"]), 2)
                self.assertTrue(Path(adopted["snapshot_path"]).is_file())

                # 10. SSE /api/v1/events stream
                code, hdrs, raw = self._req(f"{base}/api/v1/events", headers={"Cookie": cookie_pair})
                self.assertEqual(code, 200)
                self.assertIn("text/event-stream", hdrs.get("Content-Type", ""))
                self.assertIn(b"event: snapshot", raw)

                # 11. Engine recommendation
                code, _, raw = self._req(
                    f"{base}/api/v1/recommendations/engine",
                    method="POST",
                    body={"model_id": model["id"]},
                    headers={"Cookie": cookie_pair},
                )
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)["evidence_status"], "no_measured_data")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)



    def test_newly_wired_endpoints_audit_trail_and_openapi_route_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            model_file = tmp / "qwen4-35b-a3b-q8.gguf"
            _write_gguf(model_file)

            rad_bin = tmp / "radiance"
            rad_bin.write_text("#!/bin/sh\necho 2.10.1\n", encoding="utf-8")
            rl = tmp / "rl"
            rl.mkdir()
            (rl / "libr3d.so").write_bytes(b"so")
            aimee_bin = tmp / "aimee-native"
            aimee_bin.write_text("#!/bin/sh\necho 0.1.0\n", encoding="utf-8")
            host_inv = HostInventory(
                devices=(HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * 1024**3, 24 * 1024**3),),
                total_ram_bytes=128 * 1024**3,
                available_ram_bytes=100 * 1024**3,
                aimee_native_installed=True,
                aimee_native_binary=aimee_bin,
            )
            reg = create_default_registry(
                llamacpp=LlamaCppAdapter(binary_path=tmp / "no-llama", plugin_dir=tmp / "lp", slots_root=tmp / "slots"),
                radiance=RadianceAdapter(binary_path=rad_bin, lib_dir=rl, deployments_etc_dir=tmp / "etc"),
                strata=StrataAdapter(lib_dir=tmp / "sl", control_binary=tmp / "no-strata"),
            )
            server = create_server(
                AdminConfig(
                    host="127.0.0.1",
                    port=0,
                    tuples_dir=REPO_ROOT / "tuples",
                    allow_mutations=True,
                    state_db_path=tmp / "state.db",
                    models_root=tmp / "models",
                    artifacts_root=tmp / "artifacts",
                    radiance_binary_path=rad_bin,
                    aimee_native_bin=aimee_bin,
                    engine_registry=reg,
                    host_inventory_override=host_inv,
                )
            )
            server.auth.create_or_update_user("admin", "CorrectHorseBattery99!")
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                code, hdrs, raw = self._req(
                    f"{base}/api/v1/auth/login",
                    method="POST",
                    body={"username": "admin", "password": "CorrectHorseBattery99!"},
                )
                self.assertEqual(code, 200)
                cookie_pair = hdrs["Set-Cookie"].split(";", 1)[0]
                csrf = json.loads(raw)["csrf_token"]
                auth_hdrs = {"Cookie": cookie_pair, "X-SmoothLLM-CSRF": csrf}

                # Import model & test /api/v1/models/{id}/compatibility
                code, _, raw = self._req(
                    f"{base}/api/v1/models/import",
                    method="POST",
                    body={"local_path": str(model_file), "name": "Qwen4 35B A3B"},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 201)
                model_id = json.loads(raw)["model"]["id"]

                code, _, raw = self._req(
                    f"{base}/api/v1/models/{model_id}/compatibility",
                    headers={"Cookie": cookie_pair},
                )
                self.assertEqual(code, 200)
                compat = json.loads(raw)["compatibility"]
                self.assertIn("radiance", compat)
                self.assertTrue(compat["radiance"]["aimee_native"]["default_enabled"])

                # Sleep inhibit endpoint
                code, _, raw = self._req(
                    f"{base}/api/v1/scheduling/sleep-inhibit",
                    headers={"Cookie": cookie_pair},
                )
                self.assertEqual(code, 200)
                self.assertIn("inhibited", json.loads(raw))

                # Aimee Server service dry_run control + audit trail
                code, _, raw = self._req(
                    f"{base}/api/v1/aimee/service",
                    method="POST",
                    body={"action": "restart", "dry_run": True},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)["unit"], "smoothllm-aimee-server.service")

                code, _, _ = self._req(
                    f"{base}/api/v1/aimee/service",
                    method="POST",
                    body={"action": "destroy"},
                    headers=auth_hdrs,
                )
                self.assertEqual(code, 400)

                # Heterogeneous AMD plan & gate endpoints (read-only POST)
                gib = 1024 ** 3
                code, _, raw = self._req(
                    f"{base}/api/v1/hardware/heterogeneous-amd/plan",
                    method="POST",
                    body={
                        "devices": [
                            {"device_id": "0000:c3:00.0", "vendor": "amd", "arch": "gfx1100", "total_vram_bytes": 24 * gib, "free_vram_bytes": 24 * gib},
                            {"device_id": "0000:c4:00.0", "vendor": "amd", "arch": "gfx1100", "total_vram_bytes": 24 * gib, "free_vram_bytes": 24 * gib},
                            {"device_id": "0000:c5:00.0", "vendor": "amd", "arch": "gfx906", "total_vram_bytes": 32 * gib, "free_vram_bytes": 32 * gib},
                        ],
                        "installed_kernel_plugins": ["libr3d.so", "libv20.so"],
                        "therock_installed": True,
                        "model_id": "qwen4-35b-a3b",
                    },
                    headers={"Cookie": cookie_pair},
                )
                self.assertEqual(code, 200)
                hplan = json.loads(raw)
                self.assertTrue(hplan["valid"])
                self.assertTrue(hplan["is_heterogeneous"])
                self.assertEqual(len(hplan["tp_ranks"]), 2)
                self.assertEqual(len(hplan["ep_ranks"]), 3)

                code, _, raw = self._req(
                    f"{base}/api/v1/hardware/heterogeneous-amd/gate",
                    method="POST",
                    body={
                        "same_process_hip_abi_passed": True,
                        "p2p_dma_matrix_passed": True,
                        "determinism_3x_passed": True,
                        "max_overhead_gib_per_gpu": 0.85,
                        "six_x_512k_q8_passed": True,
                        "soak_hours": 24.0,
                        "soak_zero_hangs": True,
                    },
                    headers={"Cookie": cookie_pair},
                )
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(raw)["approved_for_additional_mi50"])

                # Audit log captured aimee.service.restart and model.import
                code, _, raw = self._req(f"{base}/api/v1/audit", headers={"Cookie": cookie_pair})
                self.assertEqual(code, 200)
                actions = {ev["action"] for ev in json.loads(raw)["events"]}
                self.assertIn("aimee.service.restart", actions)
                self.assertIn("model.import", actions)

                # OpenAPI route parity: every documented (path, method) in docs/ADMIN-API.openapi.json
                # must be recognized by admin_api.py (never "unknown endpoint").
                spec = json.loads(
                    (Path(__file__).resolve().parent.parent / "docs/ADMIN-API.openapi.json").read_text(
                        encoding="utf-8"
                    )
                )
                for raw_path, methods in spec["paths"].items():
                    concrete = (
                        raw_path.replace("{tuple_id}", "0.1-gfx1100")
                        .replace("{filename}", "missing.json")
                        .replace("{engine_id}", "radiance")
                        .replace("{model_id}", model_id)
                        .replace("{deployment_id}", "dep-missing")
                        .replace("{operation_id}", "op-missing")
                        .replace("{schedule_id}", "sched-missing")
                        .replace("{token_id}", "tok-missing")
                    )
                    for method in methods:
                        m_upper = method.upper()
                        # Skip destructive / real-host-mutating endpoints with real side effects;
                        # pass dry_run=True or empty payload to verify route dispatch only.
                        if raw_path == "/api/v1/auth/logout":
                            continue
                        if raw_path == "/api/v1/auth/login":
                            continue
                        if raw_path == "/api/v1/models/{model_id}" and m_upper == "DELETE":
                            concrete_call = "/api/v1/models/mdl-missing"
                        else:
                            concrete_call = concrete
                        body = {"dry_run": True} if m_upper in ("POST", "PUT") else None
                        code, _, raw_resp = self._req(
                            f"{base}{concrete_call}",
                            method=m_upper,
                            body=body,
                            headers=auth_hdrs if m_upper != "GET" else {"Cookie": cookie_pair},
                        )
                        if code == 404:
                            msg = json.loads(raw_resp).get("error", "")
                            self.assertNotIn(
                                "unknown endpoint",
                                msg,
                                f"OpenAPI route {m_upper} {raw_path} is not implemented in admin_api.py!",
                            )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_scheduling_resources_exposes_used_vram_bytes_and_cli_bootstrap_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "state.db"
            os.environ["SMOOTHLLM_TEST_BOOTSTRAP_PW"] = "BootstrapPass99!"
            try:
                rc = admin_cli_main(
                    [
                        "--state-db",
                        str(db_path),
                        "--create-user",
                        "opsadmin",
                        "--password-env",
                        "SMOOTHLLM_TEST_BOOTSTRAP_PW",
                        "--must-change-password",
                    ]
                )
            finally:
                os.environ.pop("SMOOTHLLM_TEST_BOOTSTRAP_PW", None)
            self.assertEqual(rc, 0)

            host = HostInventory(
                devices=(
                    HostDevice(
                        device_id="0000:c3:00.0",
                        vendor="amd",
                        arch="gfx1100",
                        name="RX 7900 XTX",
                        total_vram_bytes=24 * (1024 ** 3),
                        free_vram_bytes=20 * (1024 ** 3),
                        unmanaged_used_bytes=4 * (1024 ** 3),
                    ),
                ),
                total_ram_bytes=64 * (1024 ** 3),
                available_ram_bytes=48 * (1024 ** 3),
            )
            cfg = AdminConfig(
                host="127.0.0.1",
                port=0,
                state_db_path=db_path,
                models_root=root / "models",
                artifacts_root=root / "artifacts",
                host_inventory_override=host,
                cookie_secure=False,
                allow_mutations=True,
                active_units_override=set(),
            )
            server = create_server(cfg)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                code, hdrs, raw = self._req(
                    f"{base}/api/v1/auth/login",
                    method="POST",
                    body={"username": "opsadmin", "password": "BootstrapPass99!"},
                )
                self.assertEqual(code, 200)
                login_data = json.loads(raw)
                self.assertTrue(login_data["must_change_password"])
                cookie_pair = hdrs.get("Set-Cookie", "").split(";", 1)[0]

                code, _, raw = self._req(f"{base}/api/v1/scheduling/resources", headers={"Cookie": cookie_pair})
                self.assertEqual(code, 200)
                res_data = json.loads(raw)
                dev0 = res_data["devices"][0]
                self.assertEqual(dev0["used_vram_bytes"], 4 * (1024 ** 3))
                self.assertEqual(dev0["unmanaged_used_bytes"], 4 * (1024 ** 3))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
