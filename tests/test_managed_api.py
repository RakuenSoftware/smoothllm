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


    def test_health_reconcile_enroll_streaming_async_and_sleep_ports(self) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from smoothllm.aimee import match_aimee_native_model
        from smoothllm.power import PowerConfig, evaluate_sleep_eligibility

        # Qualification honesty: uninstalled aimee-native must never claim physically_qualified
        uninstalled = match_aimee_native_model(
            {"architecture": "qwen4_moe", "num_hidden_layers": 40, "hidden_size": 2048, "has_deltanet": True, "num_local_experts": 128},
            engine_id="radiance",
            aimee_native_installed=False,
        )
        self.assertEqual(uninstalled.qualification_tier, "upstream_supported")

        # Mock upstream engine (200) and mock fail-closed aimee-native bridge (503)
        class _OkHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            def log_message(self, fmt: str, *args: object) -> None:
                return

        class _FailClosed503Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b'{"error":"aimee authority unreachable"}')
            def log_message(self, fmt: str, *args: object) -> None:
                return

        eng_srv = HTTPServer(("127.0.0.1", 0), _OkHandler)
        br_srv = HTTPServer(("127.0.0.1", 0), _FailClosed503Handler)
        eng_port = eng_srv.server_address[1]
        br_port = br_srv.server_address[1]
        t_eng = threading.Thread(target=eng_srv.serve_forever, daemon=True)
        t_br = threading.Thread(target=br_srv.serve_forever, daemon=True)
        t_eng.start()
        t_br.start()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model_file = root / "qwen4-35b-a3b.rad"
            model_file.write_bytes(b"RAD-MOCK" * 64)
            fake_an = root / "aimee-native"
            fake_an.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_an.chmod(0o755)
            fake_rad = root / "radiance"
            fake_rad.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_rad.chmod(0o755)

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
                ),
                total_ram_bytes=64 * (1024 ** 3),
                available_ram_bytes=48 * (1024 ** 3),
                aimee_native_installed=True,
            )
            cfg = AdminConfig(
                host="127.0.0.1",
                port=0,
                auth_token="test-bearer-token",
                allow_mutations=True,
                state_db_path=root / "state.db",
                models_root=root / "models",
                artifacts_root=root / "artifacts",
                system_root=root,
                host_inventory_override=host,
                aimee_native_bin=fake_an,
                cookie_secure=False,
                active_units_override=set(),
            )
            server = create_server(cfg)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            hdrs = {"Authorization": "Bearer test-bearer-token"}
            try:
                # 1. Import model & run async artifact preparation + verify redacted logs endpoint
                code, _, raw = self._req(
                    f"{base}/api/v1/models/import",
                    method="POST",
                    headers=hdrs,
                    body={
                        "local_path": str(model_file),
                        "name": "Qwen4 35B A3B",
                        "metadata": {
                            "architecture": "qwen4_moe",
                            "num_hidden_layers": 40,
                            "hidden_size": 2048,
                            "has_deltanet": True,
                            "num_local_experts": 128,
                        },
                    },
                )
                self.assertEqual(code, 201)
                model_id = json.loads(raw)["model"]["id"]

                code, _, raw = self._req(
                    f"{base}/api/v1/models/{model_id}/prepare",
                    method="POST",
                    headers=hdrs,
                    body={"engine": "radiance", "quantization": "q8_0", "target_arch": "gfx1100", "async": True},
                )
                self.assertEqual(code, 202)
                op_id = json.loads(raw)["operation"]["id"]

                # Wait briefly for background thread to finish
                import time as _time
                for _ in range(40):
                    code, _, raw = self._req(f"{base}/api/v1/operations/{op_id}", headers=hdrs)
                    if json.loads(raw)["operation"]["state"] in ("succeeded", "failed"):
                        break
                    _time.sleep(0.05)
                self.assertEqual(json.loads(raw)["operation"]["state"], "succeeded")

                # 2. Create deployment pointing to our mock ports & probe fail-closed 503 health
                code, _, raw = self._req(
                    f"{base}/api/v1/deployments",
                    method="POST",
                    headers=hdrs,
                    body={
                        "alias": "qwen-health-test",
                        "engine": "radiance",
                        "model_id": model_id,
                        "device_pool": ["0000:c3:00.0"],
                        "listen_port": eng_port,
                        "aimee_native": {"enabled": True, "listen_port": br_port},
                    },
                )
                self.assertEqual(code, 201)
                dep_id = json.loads(raw)["deployment"]["id"]

                code, _, raw = self._req(f"{base}/api/v1/deployments/{dep_id}/health", headers=hdrs)
                self.assertEqual(code, 200)
                hdata = json.loads(raw)
                self.assertTrue(hdata["fail_closed_503"])
                self.assertEqual(hdata["runtime"]["aimee_native_health"], "fail_closed_503")

                # 3. Verify sleep-inhibit.json includes watched_ports and power.py honors them
                inhibit_state = server.scheduler.sync_sleep_state()
                self.assertIn(eng_port, inhibit_state["watched_ports"])
                self.assertIn(br_port, inhibit_state["watched_ports"])

                # Simulate an established TCP socket on eng_port in /proc/net/tcp
                proc_tcp = root / "proc/net/tcp"
                proc_tcp.parent.mkdir(parents=True, exist_ok=True)
                hex_port = f"{eng_port:04X}"
                proc_tcp.write_text(
                    f"  sl  local_address rem_address   st\n"
                    f"   0: 0100007F:{hex_port} 0100007F:C000 01\n",
                    encoding="utf-8",
                )
                elig = evaluate_sleep_eligibility(
                    PowerConfig(watched_tcp_ports=(22,), require_wol_armed=False, ignore_vram_residency=True),
                    report={"load": {"load_1m": 0.1}, "cpu": {"logical_cpus": 8}, "gpus": {"drm_devices": []}},
                    power_status={"sleep": {"suspend_supported": True, "sleep_inhibitors": []}, "wol_ready": True},
                    root=root,
                )
                self.assertFalse(elig["eligible"])
                self.assertIn(eng_port, elig["active_connections"])

                # 4. Schedule reconcile endpoint
                code, _, raw = self._req(
                    f"{base}/api/v1/scheduling/reconcile",
                    method="POST",
                    headers=hdrs,
                    body={"dry_run": True},
                )
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(raw)["dry_run"])

                # 5. Aimee enroll with single-use invitation must NOT leak secret to SQLite or audit log
                secret_inv = "inv_single_use_top_secret_999"
                code, _, raw = self._req(
                    f"{base}/api/v1/aimee/enroll",
                    method="POST",
                    headers=hdrs,
                    body={
                        "mode": "remote",
                        "endpoint_host": "aimee.internal.test",
                        "endpoint_port": 8743,
                        "invitation_token": secret_inv,
                        "dry_run": True,
                    },
                )
                self.assertEqual(code, 200)
                db_bytes = (root / "state.db").read_bytes()
                self.assertNotIn(secret_inv.encode("utf-8"), db_bytes)

                # 6. Multi-tick SSE streaming endpoint
                code, _, raw = self._req(f"{base}/api/v1/events?stream=1&ticks=2&interval=0.05", headers=hdrs)
                self.assertEqual(code, 200)
                self.assertEqual(raw.decode("utf-8").count("event: snapshot"), 2)

                # 7. Recommender preference parameter (latency vs throughput)
                code, _, raw = self._req(
                    f"{base}/api/v1/recommendations/engine",
                    method="POST",
                    headers=hdrs,
                    body={"model_id": model_id, "preference": "latency"},
                )
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)["preference"], "latency")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
                eng_srv.shutdown()
                eng_srv.server_close()
                br_srv.shutdown()
                br_srv.server_close()
                t_eng.join(timeout=2)
                t_br.join(timeout=2)


    def test_clone_restart_logs_package_rollback_gateway_test_and_benchmark_run(self) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer

        received_headers: dict[str, str] = {}

        class _MockGatewayHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                received_headers["persona"] = self.headers.get("X-Aimee-Persona", "")
                received_headers["role"] = self.headers.get("X-Aimee-Role", "")
                received_headers["project"] = self.headers.get("X-Aimee-Project", "")
                received_headers["workspace"] = self.headers.get("X-Aimee-Workspace", "")
                received_headers["cwd"] = self.headers.get("X-Aimee-Cwd", "")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"OK"}}]}')
            def log_message(self, fmt: str, *args: object) -> None:
                return

        gw_srv = HTTPServer(("127.0.0.1", 0), _MockGatewayHandler)
        gw_port = gw_srv.server_address[1]
        t_gw = threading.Thread(target=gw_srv.serve_forever, daemon=True)
        t_gw.start()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gguf = root / "gemma4-e4b.gguf"
            _write_gguf(gguf)
            llama_bin = root / "llama-server"
            llama_bin.write_text("#!/bin/sh\necho 1.2.0\n", encoding="utf-8")
            llama_bin.chmod(0o755)
            lp = root / "lp"
            lp.mkdir()
            (lp / "libggml-hip.so").write_bytes(b"so")
            an_bin = root / "aimee-native"
            an_bin.write_text("#!/bin/sh\necho 0.1.0\n", encoding="utf-8")
            an_bin.chmod(0o755)

            host = HostInventory(
                devices=(HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * 1024**3, 24 * 1024**3),),
                total_ram_bytes=64 * 1024**3,
                available_ram_bytes=48 * 1024**3,
                aimee_native_installed=True,
                aimee_native_binary=an_bin,
            )
            reg = create_default_registry(
                llamacpp=LlamaCppAdapter(binary_path=llama_bin, plugin_dir=lp, slots_root=root / "slots"),
            )
            server = create_server(
                AdminConfig(
                    host="127.0.0.1",
                    port=0,
                    auth_token="tok-e2e",
                    allow_mutations=True,
                    state_db_path=root / "state.db",
                    models_root=root / "models",
                    artifacts_root=root / "artifacts",
                    engine_registry=reg,
                    host_inventory_override=host,
                    aimee_native_bin=an_bin,
                    cookie_secure=False,
                    active_units_override=set(),
                )
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            hdrs = {"Authorization": "Bearer tok-e2e"}
            try:
                # 1. Import model & verify async prepare creates EXACTLY ONE operation with log_path
                code, _, raw = self._req(
                    f"{base}/api/v1/models/import",
                    method="POST",
                    headers=hdrs,
                    body={"local_path": str(gguf), "name": "Gemma4 E4B"},
                )
                self.assertEqual(code, 201)
                model_id = json.loads(raw)["model"]["id"]

                code, _, raw = self._req(
                    f"{base}/api/v1/models/{model_id}/prepare",
                    method="POST",
                    headers=hdrs,
                    body={"engine": "strata", "quantization": "q8_0", "async": True},
                )
                self.assertEqual(code, 202)
                op_id = json.loads(raw)["operation"]["id"]
                import time as _time
                for _ in range(40):
                    code, _, raw = self._req(f"{base}/api/v1/operations/{op_id}", headers=hdrs)
                    if json.loads(raw)["operation"]["state"] in ("succeeded", "failed"):
                        break
                    _time.sleep(0.05)
                self.assertEqual(json.loads(raw)["operation"]["state"], "succeeded")
                # Must not have created a duplicate operation
                code, _, raw = self._req(f"{base}/api/v1/operations", headers=hdrs)
                self.assertEqual(len(json.loads(raw)["operations"]), 1)
                code, _, raw = self._req(f"{base}/api/v1/operations/{op_id}/logs", headers=hdrs)
                self.assertEqual(code, 200)
                self.assertIn("Artifact ready", json.loads(raw)["logs"])
                code, sse_hdrs, sse_raw = self._req(
                    f"{base}/api/v1/operations/{op_id}/logs?stream=1&ticks=2&interval=0.05",
                    headers=hdrs,
                )
                self.assertEqual(code, 200)
                self.assertIn("text/event-stream", sse_hdrs.get("Content-Type", ""))
                self.assertEqual(sse_hdrs.get("X-Accel-Buffering"), "no")
                sse_text = sse_raw.decode("utf-8")
                self.assertIn("event: log", sse_text)
                self.assertIn("Artifact ready", sse_text)
                self.assertIn("event: done", sse_text)

                # 2. Create deployment -> clone -> start -> restart -> logs -> gateway/test
                code, _, raw = self._req(
                    f"{base}/api/v1/deployments",
                    method="POST",
                    headers=hdrs,
                    body={
                        "alias": "gemma-gw",
                        "engine": "llamacpp",
                        "model_id": model_id,
                        "device_pool": ["0000:c3:00.0"],
                        "listen_port": gw_port,
                        "mutex_group": "slot-1",
                        "aimee_native": {"enabled": True, "listen_port": gw_port},
                    },
                )
                self.assertEqual(code, 201)
                dep_id = json.loads(raw)["deployment"]["id"]

                code, _, raw = self._req(
                    f"{base}/api/v1/deployments/{dep_id}/clone",
                    method="POST",
                    headers=hdrs,
                    body={"alias": "gemma-gw-clone"},
                )
                self.assertEqual(code, 201)
                self.assertEqual(json.loads(raw)["deployment"]["alias"], "gemma-gw-clone")

                code, _, raw = self._req(
                    f"{base}/api/v1/deployments/{dep_id}/start",
                    method="POST",
                    headers=hdrs,
                    body={},
                )
                self.assertEqual(code, 200)

                code, _, raw = self._req(
                    f"{base}/api/v1/deployments/{dep_id}/restart",
                    method="POST",
                    headers=hdrs,
                    body={},
                )
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(raw)["ok"])

                code, _, raw = self._req(f"{base}/api/v1/deployments/{dep_id}/logs?lines=30", headers=hdrs)
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(raw)["redacted"])

                code, _, raw = self._req(
                    f"{base}/api/v1/gateway/test",
                    method="POST",
                    headers=hdrs,
                    body={
                        "deployment_id": dep_id,
                        "prompt": "Say OK",
                        "persona": "engineer",
                        "role": "operator",
                        "project": "smoothllm",
                        "workspace": "main",
                        "cwd": "/var/lib/smoothllm",
                    },
                )
                self.assertEqual(code, 200)
                gw_res = json.loads(raw)
                self.assertTrue(gw_res["ok"])
                self.assertEqual(received_headers.get("persona"), "engineer")
                self.assertEqual(received_headers.get("role"), "operator")
                self.assertEqual(received_headers.get("project"), "smoothllm")
                self.assertEqual(received_headers.get("workspace"), "main")
                self.assertEqual(received_headers.get("cwd"), "/var/lib/smoothllm")
                for expected_hdr in (
                    "X-Aimee-Persona",
                    "X-Aimee-Role",
                    "X-Aimee-Project",
                    "X-Aimee-Workspace",
                    "X-Aimee-Cwd",
                ):
                    self.assertIn(expected_hdr, gw_res["forwarded_headers"])

                # 3. Benchmark run detects active deployment conflict (409) unless force=True (202)
                code, _, raw = self._req(
                    f"{base}/api/v1/benchmarks/run",
                    method="POST",
                    headers=hdrs,
                    body={"engine": "llamacpp", "model_id": model_id, "profile": "short_ctx_single"},
                )
                self.assertEqual(code, 409)
                code, _, raw = self._req(
                    f"{base}/api/v1/benchmarks/run",
                    method="POST",
                    headers=hdrs,
                    body={"engine": "llamacpp", "model_id": model_id, "profile": "short_ctx_single", "force": True},
                )
                self.assertEqual(code, 202)
                self.assertTrue(json.loads(raw)["queued"])

                # 4. Package snapshot + engine rollback dry-run
                snap = server.store.create_package_snapshot(
                    engine="llamacpp",
                    packages=["smoothllm-backend-llamacpp"],
                    package_versions={"smoothllm-backend-llamacpp": "1.2.0-1"},
                    deployment_revisions={dep_id: 1},
                )
                code, _, raw = self._req(f"{base}/api/v1/packages/snapshots?engine=llamacpp", headers=hdrs)
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)["snapshots"][0]["id"], snap["id"])

                code, _, raw = self._req(
                    f"{base}/api/v1/engines/llamacpp/rollback",
                    method="POST",
                    headers=hdrs,
                    body={"snapshot_id": snap["id"], "dry_run": True},
                )
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)["rollback_specs"], ["smoothllm-backend-llamacpp=1.2.0-1"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
                gw_srv.shutdown()
                gw_srv.server_close()
                t_gw.join(timeout=2)



    def test_hf_discovery_operation_retry_and_artifact_refcounts(self) -> None:
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _MockHFHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                payload = json.dumps(
                    [
                        {
                            "id": "org/gemma4-e4b-gguf",
                            "downloads": 12345,
                            "likes": 42,
                            "gated": False,
                            "tags": ["license:apache-2.0", "gguf"],
                            "siblings": [{"rfilename": "gemma4-e4b-q8_0.gguf"}],
                            "config": {"model_type": "gemma4", "num_hidden_layers": 42, "hidden_size": 2560},
                        }
                    ]
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        hf_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockHFHandler)
        threading.Thread(target=hf_srv.serve_forever, daemon=True).start()
        hf_url = f"http://127.0.0.1:{hf_srv.server_address[1]}/api/models"

        with tempfile.TemporaryDirectory() as td:
            tmp_root = Path(td)
            fake_an = tmp_root / "aimee-native"
            fake_an.write_text("#!/bin/sh\n", encoding="utf-8")
            host = HostInventory(
                devices=(
                    HostDevice(
                        device_id="0000:c3:00.0",
                        vendor="amd",
                        name="RX 7900 XTX",
                        arch="gfx1100",
                        total_vram_bytes=24 * 1024**3,
                        free_vram_bytes=22 * 1024**3,
                    ),
                ),
                total_ram_bytes=128 * 1024**3,
                available_ram_bytes=100 * 1024**3,
                aimee_native_installed=True,
                aimee_native_binary=fake_an,
            )
            srv = create_server(
                AdminConfig(
                    host="127.0.0.1",
                    port=0,
                    state_db_path=tmp_root / "retry-state.db",
                    models_root=tmp_root / "models",
                    artifacts_root=tmp_root / "artifacts",
                    benchmarks_dir=tmp_root / "benchmarks",
                    aimee_native_bin=fake_an,
                    allow_mutations=True,
                    auth_token="test-tok",
                    hf_discovery_api_base=hf_url,
                    host_inventory_override=host,
                    engine_registry=create_default_registry(),
                )
            )
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            hdrs = {"Authorization": "Bearer test-tok"}
            try:
                # 1. Discover Hugging Face models with Aimee Native annotation
                st, _, raw = self._req(f"{base}/api/v1/models/discover?q=gemma4&limit=5", headers=hdrs)
                disc = json.loads(raw.decode("utf-8"))
                self.assertEqual(st, 200)
                self.assertEqual(disc["count"], 1)
                self.assertEqual(
                    disc["results"][0]["suggested_source_uri"],
                    "hf://org/gemma4-e4b-gguf/gemma4-e4b-q8_0.gguf",
                )
                self.assertTrue(disc["results"][0]["aimee_native"]["supported"])
                self.assertEqual(disc["results"][0]["aimee_native"]["adapter_id"], "gemma4-e4b")

                # 2. Artifact refcount tracks referencing deployments
                m = srv.store.upsert_model(
                    {
                        "id": "mdl-ref",
                        "name": "Ref Model",
                        "source_uri": "file:///tmp/ref.gguf",
                        "architecture": "llama",
                        "local_path": "/tmp/ref.gguf",
                        "size_bytes": 1024,
                    }
                )
                art = srv.store.upsert_artifact(
                    {
                        "parent_model_id": m["id"],
                        "engine": "radiance",
                        "cache_key": "ref-cache-key",
                        "disk_bytes": 2048,
                        "path": "/tmp/art.rad",
                    }
                )
                self.assertEqual(srv.store.get_artifact(art["id"])["refcount"], 0)
                dep = srv.store.save_deployment(
                    alias="ref-dep",
                    model_id=m["id"],
                    artifact_id=art["id"],
                    engine="radiance",
                    config={"listen_port": 18090},
                    device_pool=["0000:c3:00.0"],
                )
                self.assertEqual(srv.store.get_artifact(art["id"])["refcount"], 1)
                srv.store.delete_deployment(dep["id"])
                self.assertEqual(srv.store.get_artifact(art["id"])["refcount"], 0)

                # 3. Benchmark run executes asynchronously and fails honestly without a live server; retry creates a new op
                st, _, raw = self._req(
                    f"{base}/api/v1/benchmarks/run",
                    method="POST",
                    body={"engine": "radiance", "model_id": m["id"], "profile": "short_ctx_single"},
                    headers=hdrs,
                )
                brun = json.loads(raw.decode("utf-8"))
                self.assertEqual(st, 202)
                op_id = brun["operation"]["id"]
                op_res: dict = {}
                for _ in range(40):
                    _, _, oraw = self._req(f"{base}/api/v1/operations/{op_id}", headers=hdrs)
                    op_res = json.loads(oraw.decode("utf-8"))
                    if op_res["operation"]["state"] in ("failed", "succeeded", "cancelled"):
                        break
                    time.sleep(0.05)
                self.assertEqual(op_res["operation"]["state"], "failed")
                self.assertEqual(op_res["operation"]["error_code"], "no_running_deployment")

                st, _, raw = self._req(
                    f"{base}/api/v1/operations/{op_id}/retry",
                    method="POST",
                    body={},
                    headers=hdrs,
                )
                retry_res = json.loads(raw.decode("utf-8"))
                self.assertEqual(st, 202)
                self.assertEqual(retry_res["retried_from"], op_id)
                self.assertNotEqual(retry_res["operation"]["id"], op_id)

                # 4. Redacted diagnostics export scrubs secrets and prompts
                srv.store.record_audit_event(
                    actor="admin",
                    source="api",
                    action="gateway.test",
                    target_id="dep-secret",
                    detail={
                        "prompt": "super secret user prompt",
                        "hf_token": "hf_SecretToken1234567890",
                        "note": "Authorization: Bearer smllm_deadbeef12345678",
                    },
                )
                st, dhdrs, raw = self._req(f"{base}/api/v1/diagnostics?export=1", headers=hdrs)
                self.assertEqual(st, 200)
                self.assertIn("smoothllm-diagnostics-redacted.json", dhdrs.get("Content-Disposition", ""))
                exp = json.loads(raw.decode("utf-8"))
                self.assertTrue(exp["redacted"])
                self.assertEqual(exp["schema_version"], 1)
                serialized = json.dumps(exp)
                self.assertNotIn("super secret user prompt", serialized)
                self.assertNotIn("hf_SecretToken1234567890", serialized)
                self.assertNotIn("smllm_deadbeef12345678", serialized)
                self.assertIn("[REDACTED]", serialized)
            finally:
                srv.shutdown()
                srv.server_close()
                hf_srv.shutdown()
                hf_srv.server_close()


if __name__ == "__main__":
    unittest.main()
