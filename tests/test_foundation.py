"""Unit tests for PR #56 M1/M2 foundation modules: state, auth, hostctl, and aimee."""

from __future__ import annotations

import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from smoothllm.adapters.base import build_host_inventory_from_snapshot
from smoothllm.aimee import (
    SUPPORTED_AIMEE_MODELS,
    AimeeNativePolicy,
    build_aimee_native_bridge_spec,
    inspect_aimee_status,
    match_aimee_native_model,
    verify_mtls_profile_dir,
)
from smoothllm.auth import (
    AuthManager,
    build_session_cookie_header,
    hash_password,
    parse_session_cookie,
    verify_password,
)
from smoothllm.hostctl import (
    HostCtlClient,
    HostCtlConfig,
    HostCtlDispatcher,
    HostCtlServer,
    validate_apt_package,
    validate_networkd_filename,
    validate_unit_name,
)
from smoothllm.inventory import DeviceObservation, InventorySnapshot
from smoothllm.state import StateStore


class TestStateStore(unittest.TestCase):
    def test_wal_mode_migrations_reconciliation_and_zero_secret_enrollment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state.db"
            store = StateStore(db_path)
            self.assertEqual(store.schema_version(), 2)
            self.assertEqual(store.journal_mode(), "wal")

            # Model + deployment + revision + rollback
            model = store.upsert_model(
                {
                    "id": "mdl-qwen4",
                    "name": "Qwen4 35B A3B",
                    "source_uri": "hf://Qwen/Qwen4-35B-A3B",
                    "architecture": "qwen4exp_fp8",
                    "aimee_native_adapter_id": "qwen4-35b-a3b",
                    "size_bytes": 35 * 1024**3,
                }
            )
            self.assertEqual(model["aimee_native_adapter_id"], "qwen4-35b-a3b")

            dep1 = store.save_deployment(
                deployment_id="dep-qwen4",
                alias="qwen4",
                model_id="mdl-qwen4",
                engine="radiance",
                config={"max_num_seqs": 4, "aimee_native": {"enabled": True}},
                device_pool=["0000:c3:00.0", "0000:c4:00.0"],
                actor="tester",
            )
            self.assertEqual(dep1["revision"], 1)
            dep2 = store.save_deployment(
                deployment_id="dep-qwen4",
                alias="qwen4",
                model_id="mdl-qwen4",
                engine="radiance",
                config={"max_num_seqs": 6, "aimee_native": {"enabled": True}},
                device_pool=["0000:c3:00.0", "0000:c4:00.0"],
                actor="tester",
            )
            self.assertEqual(dep2["revision"], 2)
            rolled = store.rollback_deployment("dep-qwen4", target_revision=1, actor="tester")
            self.assertEqual(rolled["revision"], 3)
            self.assertEqual(rolled["config"]["max_num_seqs"], 4)

            # Startup reconciliation marks running ops failed and releases inactive leases
            op = store.create_operation(kind="download", target_id="mdl-qwen4", state="running")
            store.update_deployment_runtime("dep-qwen4", readiness="ready", pid=12345)
            store.set_reservations("dep-qwen4", {"0000:c3:00.0": (10 * 1024**3, 1024**3)})
            rec = store.reconcile_on_startup(active_units=set())
            self.assertIn(op["id"], rec["interrupted_operations"])
            self.assertIn("dep-qwen4", rec["released_deployments"])
            self.assertEqual(store.get_operation(op["id"])["state"], "failed")
            self.assertEqual(store.list_active_reservations(), [])

            # Zero-secret boundary on aimee_enrollment
            with self.assertRaises(ValueError):
                store.set_aimee_enrollment({"mode": "remote", "client_key": "SECRET"})
            with self.assertRaises(ValueError):
                store.set_aimee_enrollment({"mode": "remote", "bearer_token": "SECRET"})
            enr = store.set_aimee_enrollment(
                {
                    "mode": "remote",
                    "endpoint_host": "aimee.local",
                    "endpoint_port": 8743,
                    "profile_dir": "/var/lib/smoothllm/aimee-client",
                    "status": "enrolled",
                }
            )
            self.assertEqual(enr["endpoint_host"], "aimee.local")


class TestAuthManager(unittest.TestCase):
    def test_password_cookie_csrf_and_api_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            auth = AuthManager(store, static_bearer_token="legacy-static", idle_timeout_seconds=1800)

            h = hash_password("correct-horse-battery")
            self.assertTrue(verify_password("correct-horse-battery", h))
            self.assertFalse(verify_password("wrong-password", h))

            auth.create_or_update_user("admin", "admin-pass-1234")
            raw_session, payload = auth.login("admin", "admin-pass-1234", now_ts=1000.0)
            cookie_hdr = build_session_cookie_header(raw_session)
            self.assertIn("HttpOnly", cookie_hdr)
            self.assertIn("SameSite=Strict", cookie_hdr)
            self.assertIn("Secure", cookie_hdr)
            self.assertEqual(parse_session_cookie(cookie_hdr), raw_session)

            # Cookie read succeeds
            principal, code, _ = auth.authenticate_request(
                authorization_header=None,
                cookie_header=f"smoothllm_session={raw_session}",
                csrf_header=None,
                is_mutation=False,
                now_ts=1100.0,
            )
            self.assertEqual(code, 200)
            self.assertEqual(principal.actor, "admin")

            # Cookie mutation without CSRF fails with 403
            principal, code, _ = auth.authenticate_request(
                authorization_header=None,
                cookie_header=f"smoothllm_session={raw_session}",
                csrf_header=None,
                is_mutation=True,
                now_ts=1100.0,
            )
            self.assertEqual(code, 403)

            # Cookie mutation with valid CSRF succeeds
            principal, code, _ = auth.authenticate_request(
                authorization_header=None,
                cookie_header=f"smoothllm_session={raw_session}",
                csrf_header=payload["csrf_token"],
                is_mutation=True,
                now_ts=1100.0,
            )
            self.assertEqual(code, 200)

            # Idle expiry
            _, code, _ = auth.authenticate_request(
                authorization_header=None,
                cookie_header=f"smoothllm_session={raw_session}",
                csrf_header=None,
                is_mutation=False,
                now_ts=4000.0,
            )
            self.assertEqual(code, 401)

            # Revocable API token
            raw_tok, tok_meta = auth.create_api_token("ci-runner")
            principal, code, _ = auth.authenticate_request(
                authorization_header=f"Bearer {raw_tok}",
                cookie_header=None,
                csrf_header=None,
                is_mutation=True,
            )
            self.assertEqual(code, 200)
            self.assertEqual(principal.actor, "token:ci-runner")
            self.assertTrue(auth.revoke_api_token(tok_meta["id"]))
            _, code, _ = auth.authenticate_request(
                authorization_header=f"Bearer {raw_tok}",
                cookie_header=None,
                csrf_header=None,
                is_mutation=False,
            )
            self.assertEqual(code, 403)


class TestHostCtl(unittest.TestCase):
    def test_allowlists_and_unix_socket_rpc(self) -> None:
        self.assertEqual(validate_unit_name("smoothllm-deploy@qwen4.service"), "smoothllm-deploy@qwen4.service")
        self.assertEqual(
            validate_unit_name("smoothllm-aimee-native@qwen4.service"),
            "smoothllm-aimee-native@qwen4.service",
        )
        with self.assertRaises(PermissionError):
            validate_unit_name("sshd.service")
        with self.assertRaises(ValueError):
            validate_unit_name("radiance.service;id")
        with self.assertRaises(ValueError):
            validate_networkd_filename("../etc/passwd")
        self.assertEqual(validate_apt_package("smoothllm-aimee-native"), "smoothllm-aimee-native")
        with self.assertRaises(PermissionError):
            validate_apt_package("curl")

        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "hostctl.sock"
            cfg = HostCtlConfig(
                socket_path=sock_path,
                system_root=Path(tmp) / "root",
                networkd_dir=Path(tmp) / "networkd",
                deployments_etc_dir=Path(tmp) / "deployments",
                allowed_uids=(os.getuid(),),
            )
            server = HostCtlServer(cfg)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                client = HostCtlClient(sock_path)
                self.assertTrue(client.call({"action": "ping"})["ok"])
                res = client.call(
                    {
                        "action": "systemctl",
                        "subaction": "restart",
                        "unit": "smoothllm-deploy@dep1.service",
                        "dry_run": True,
                    }
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["argv"], ["systemctl", "restart", "smoothllm-deploy@dep1.service"])

                denied = client.call(
                    {
                        "action": "systemctl",
                        "subaction": "stop",
                        "unit": "systemd-journald.service",
                    }
                )
                self.assertFalse(denied["ok"])
                self.assertEqual(denied["code"], "forbidden")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


class TestAimeeAndInventoryBridge(unittest.TestCase):
    def test_supported_models_match_and_mtls_verification(self) -> None:
        self.assertEqual(len(SUPPORTED_AIMEE_MODELS), 9)
        qwen4 = match_aimee_native_model(
            {"architecture": "qwen4exp_fp8", "num_local_experts": 128, "has_gated_deltanet": True},
            aimee_native_installed=True,
            engine_id="radiance",
        )
        self.assertTrue(qwen4.supported)
        self.assertEqual(qwen4.adapter_id, "qwen4-35b-a3b")
        self.assertTrue(qwen4.default_enabled)
        self.assertEqual(qwen4.qualification_tier, "physically_qualified")

        # Non-radiance engine must not falsely claim physically_qualified
        qwen4_llama = match_aimee_native_model(
            {"aimee_native_adapter_id": "qwen4-35b-a3b"},
            aimee_native_installed=True,
            engine_id="llamacpp",
        )
        self.assertEqual(qwen4_llama.qualification_tier, "package_built")

        unsup = match_aimee_native_model({"architecture": "llama", "num_hidden_layers": 32})
        self.assertFalse(unsup.supported)
        self.assertFalse(unsup.default_enabled)

        bridge = build_aimee_native_bridge_spec(
            deployment_id="dep1",
            engine_id="radiance",
            adapter_id="qwen4-35b-a3b",
            upstream_port=8081,
            policy=AimeeNativePolicy(),
        )
        self.assertEqual(bridge["systemd_unit"], "smoothllm-aimee-native@dep1.service")
        self.assertEqual(bridge["binds_to"], "smoothllm-deploy@dep1.service")
        self.assertTrue(bridge["stop_before_engine"])
        self.assertIn("--radiance-url", bridge["argv"])
        self.assertNotIn("--upstream-url", bridge["argv"])

        si_bridge = build_aimee_native_bridge_spec(
            deployment_id="dep-si",
            engine_id="smoothinfer",
            adapter_id="nemochonk-nano-95b",
            upstream_port=8000,
            policy=AimeeNativePolicy(),
        )
        self.assertIn("serve-smoothinfer", si_bridge["argv"])
        self.assertIn("--smoothinfer-url", si_bridge["argv"])
        self.assertTrue(si_bridge["three_slot_banks"])
        self.assertIn("127.0.0.1:8001", si_bridge["argv"])
        self.assertIn("http://127.0.0.1:8000", si_bridge["argv"])

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "aimee-client"
            (pdir / "tls").mkdir(parents=True)
            for rel in ("remote.conf", "tls/client.crt", "tls/client.key", "remote-ca.pem"):
                p = pdir / rel
                p.write_text("placeholder", encoding="utf-8")
                os.chmod(p, 0o600)
            ok = verify_mtls_profile_dir(pdir)
            self.assertTrue(ok["enrolled"])
            self.assertTrue(ok["secure"])

            os.chmod(pdir / "tls/client.key", 0o644)
            bad = verify_mtls_profile_dir(pdir)
            self.assertFalse(bad["secure"])

            inkling = match_aimee_native_model(
                {"architecture": "inkling2", "general.name": "Inkling-2-Mini"},
                aimee_native_installed=True,
                engine_id="smoothinfer",
            )
            self.assertTrue(inkling.supported)
            self.assertEqual(inkling.adapter_id, "inkling-2-mini")

            missing_sock = Path(tmp) / "no-aimee-home" / "aimee-http.sock"
            st = inspect_aimee_status(
                enrollment={"profile_dir": str(pdir), "mode": "local"},
                embedded_socket_path=missing_sock,
            )
            self.assertEqual(st["transport"], "unconfigured")
            self.assertIsNotNone(st["fail_closed_warning"])

            # Local embedded UDS socket clears fail_closed_warning with zero mTLS required
            uds_dir = Path(tmp) / "embedded-home"
            uds_dir.mkdir(mode=0o710)
            os.chmod(uds_dir, 0o710)
            uds_sock = uds_dir / "aimee-http.sock"
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.bind(str(uds_sock))
                os.chmod(uds_sock, 0o660)
                st_uds = inspect_aimee_status(
                    enrollment={"profile_dir": str(pdir), "mode": "local"},
                    embedded_socket_path=uds_sock,
                )
                self.assertEqual(st_uds["transport"], "unix")
                self.assertTrue(st_uds["embedded_uds"]["ready"])
                self.assertIsNone(st_uds["fail_closed_warning"])
            finally:
                s.close()

    def test_inventory_snapshot_preserves_unknown_vram_as_none(self) -> None:
        snap = InventorySnapshot(
            total_ram_bytes=64 * 1024**3,
            available_ram_bytes=None,
            devices=(
                DeviceObservation(
                    device_id="0000:00:02.0",
                    vendor="intel",
                    pci_vendor_id="0x8086",
                    pci_device_id="0xa780",
                    arch="rpl-s",
                    numa_node=0,
                    total_vram_bytes=None,
                    used_vram_bytes=None,
                    free_vram_bytes=None,
                ),
            ),
        )
        inv = build_host_inventory_from_snapshot(snap)
        self.assertEqual(len(inv.devices), 1)
        self.assertIsNone(inv.devices[0].total_vram_bytes)
        self.assertIsNone(inv.devices[0].free_vram_bytes)
        self.assertEqual(inv.devices[0].arch, "rpl-s")


if __name__ == "__main__":
    unittest.main()
