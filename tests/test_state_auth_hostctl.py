"""Tests for SQLite state store, auth/CSRF, smoothllm-hostctl, and Aimee core (ADR-0001 & ADR-0007)."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path

from smoothllm.aimee import (
    SUPPORTED_AIMEE_MODELS,
    AimeeNativePolicy,
    build_aimee_native_bridge_spec,
    match_aimee_native_model,
    verify_mtls_profile_dir,
)
from smoothllm.auth import (
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    AuthManager,
    build_session_cookie_header,
)
from smoothllm.hostctl import (
    HostCtlClient,
    HostCtlConfig,
    HostCtlDispatcher,
    HostCtlServer,
)
from smoothllm.state import StateStore


class TestStateStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "state.db"
        self.store = StateStore(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()


    def test_v1_to_v2_migration_creates_backup_and_package_snapshots(self) -> None:
        import sqlite3
        from smoothllm.state import _MIGRATION_0001, StateStore

        v1_db = Path(self._tmp.name) / "v1_upgrade.db"
        conn = sqlite3.connect(str(v1_db))
        conn.executescript(_MIGRATION_0001)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (1, '0001_initial_managed_inference_schema', '2026-12-17T00:00:00+00:00')"
        )
        conn.commit()
        conn.close()

        upgraded = StateStore(v1_db)
        self.assertEqual(upgraded.schema_version(), 2)
        backups = list(Path(self._tmp.name).glob("v1_upgrade.db.bak-v1-*"))
        self.assertEqual(len(backups), 1)

        snap = upgraded.create_package_snapshot(
            engine="radiance",
            packages=["smoothllm-backend-radiance", "smoothllm-backend-radiance-r3d"],
            package_versions={"smoothllm-backend-radiance": "2.10.1-1"},
            deployment_revisions={"dep-1": 2},
            artifact_ids=["art-1"],
            notes="Pre-upgrade snapshot",
            actor="admin",
        )
        self.assertEqual(snap["engine"], "radiance")
        self.assertEqual(len(upgraded.list_package_snapshots(engine="radiance")), 1)

    def test_wal_mode_and_schema_version(self) -> None:
        self.assertEqual(self.store.journal_mode(), "wal")
        self.assertEqual(self.store.schema_version(), 2)

    def test_persistent_connection_pragmas_close_and_inode_reopen(self) -> None:
        with self.store._tx() as c1:
            id1 = id(c1)
            sync_mode = c1.execute("PRAGMA synchronous;").fetchone()[0]
            temp_store = c1.execute("PRAGMA temp_store;").fetchone()[0]
            mmap_size = c1.execute("PRAGMA mmap_size;").fetchone()[0]
        with self.store._tx() as c2:
            id2 = id(c2)
        self.assertEqual(id1, id2, "expected persistent SQLite connection reuse")
        self.assertEqual(sync_mode, 1)  # NORMAL
        self.assertEqual(temp_store, 2)  # MEMORY
        self.assertGreaterEqual(mmap_size, 64 * 1024 * 1024)

        self.store.close()
        self.assertIsNone(self.store._conn)
        with self.store._tx() as c3:
            self.assertIsNotNone(c3)
            # Simulate atomic file replacement changing inode
            self.store._conn_inode = -1
        with self.store._tx() as c4:
            self.assertNotEqual(id(c3), id(c4))
        self.store.close()

    def test_models_artifacts_deployments_and_rollback(self) -> None:
        mdl = self.store.upsert_model(
            {
                "id": "mdl-qwen4",
                "name": "Qwen4 35B A3B",
                "source_uri": "hf://org/qwen4-35b-a3b",
                "architecture": "qwen4exp",
                "aimee_native_adapter_id": "qwen4-35b-a3b",
                "local_path": "/var/lib/smoothllm/models/qwen4.rad",
                "size_bytes": 38 * 1024**3,
            }
        )
        self.assertEqual(mdl["id"], "mdl-qwen4")
        art = self.store.upsert_artifact(
            {
                "parent_model_id": "mdl-qwen4",
                "engine": "radiance",
                "cache_key": "sha256:abc:radiance:q8:gfx1100",
                "disk_bytes": 38 * 1024**3,
                "path": "/var/lib/smoothllm/artifacts/qwen4.rad",
            }
        )
        self.assertEqual(art["engine"], "radiance")
        self.assertEqual(self.store.get_artifact_by_cache_key(art["cache_key"])["id"], art["id"])

        dep = self.store.save_deployment(
            deployment_id="dep-qwen4",
            alias="qwen4-prod",
            model_id="mdl-qwen4",
            artifact_id=art["id"],
            engine="radiance",
            config={"max_tokens_per_seq": 65536, "aimee_native": {"enabled": True}},
            device_pool=["0000:c3:00.0", "0000:c4:00.0"],
            actor="alice",
        )
        self.assertEqual(dep["revision"], 1)
        self.assertEqual(dep["runtime"]["aimee_native_unit"], "smoothllm-aimee-native@dep-qwen4.service")

        dep2 = self.store.save_deployment(
            deployment_id="dep-qwen4",
            alias="qwen4-prod",
            model_id="mdl-qwen4",
            artifact_id=art["id"],
            engine="radiance",
            config={"max_tokens_per_seq": 131072, "aimee_native": {"enabled": True}},
            device_pool=["0000:c3:00.0", "0000:c4:00.0"],
            actor="alice",
        )
        self.assertEqual(dep2["revision"], 2)
        self.assertEqual(dep2["config"]["max_tokens_per_seq"], 131072)

        rolled = self.store.rollback_deployment("dep-qwen4", actor="bob")
        self.assertEqual(rolled["revision"], 3)
        self.assertEqual(rolled["config"]["max_tokens_per_seq"], 65536)
        self.assertEqual(len(rolled["revisions"]), 3)

    def test_crash_restart_reconciliation(self) -> None:
        self.store.upsert_model({"id": "mdl-1", "name": "Test"})
        dep = self.store.save_deployment(
            deployment_id="dep-1",
            alias="d1",
            model_id="mdl-1",
            engine="llamacpp",
            config={},
            device_pool=["0000:01:00.0"],
        )
        self.store.update_deployment_runtime("dep-1", readiness="ready", pid=12345, actual_vram_bytes=4096)
        self.store.set_reservations("dep-1", {"0000:01:00.0": (4096, 1024)})
        op = self.store.create_operation(kind="download", target_id="mdl-1", state="running")

        rec = self.store.reconcile_on_startup(active_units=set())
        self.assertIn(op["id"], rec["interrupted_operations"])
        self.assertIn(dep["id"], rec["released_deployments"])

        op_after = self.store.get_operation(op["id"])
        self.assertEqual(op_after["state"], "failed")
        self.assertEqual(op_after["error_code"], "interrupted_by_restart")
        self.assertEqual(self.store.list_active_reservations(), [])
        self.assertEqual(self.store.get_deployment("dep-1")["runtime"]["readiness"], "stopped")

    def test_aimee_enrollment_refuses_secrets(self) -> None:
        for secret_key in ("private_key", "client_key", "bearer_token", "invitation_secret", "memory_payload"):
            with self.assertRaises(ValueError):
                self.store.set_aimee_enrollment({"mode": "remote", secret_key: "top-secret"})

        saved = self.store.set_aimee_enrollment(
            {
                "mode": "remote",
                "endpoint_host": "aimee.local",
                "endpoint_port": 8743,
                "profile_dir": "/var/lib/smoothllm/aimee-client",
                "status": "enrolled",
            }
        )
        self.assertEqual(saved["mode"], "remote")
        self.assertEqual(saved["endpoint_host"], "aimee.local")

    def test_schedules_benchmarks_and_audit_events(self) -> None:
        self.store.upsert_model({"id": "mdl-1", "name": "Test"})
        self.store.save_deployment(
            deployment_id="dep-1",
            alias="d1",
            model_id="mdl-1",
            engine="llamacpp",
            config={},
            device_pool=["0000:01:00.0"],
        )
        sch = self.store.save_schedule(
            deployment_id="dep-1",
            kind="window",
            spec={"days": [0, 1, 2, 3, 4], "start": "08:00", "end": "18:00"},
            timezone_name="Europe/Amsterdam",
        )
        self.assertEqual(self.store.list_schedules(deployment_id="dep-1")[0]["id"], sch["id"])
        bmk = self.store.record_benchmark(
            engine="radiance",
            model_id="mdl-1",
            hardware_arch="gfx1100",
            metrics={"tg_tok_s": 709.7},
        )
        self.assertEqual(self.store.list_benchmarks(engine="radiance")[0]["id"], bmk["id"])
        evt_id = self.store.record_audit_event(
            actor="alice", source="api", action="deployment.start", target_id="dep-1", outcome="ok"
        )
        self.assertGreater(evt_id, 0)
        self.assertEqual(self.store.list_audit_events()[0]["action"], "deployment.start")


class TestAuthManager(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self._tmp.name) / "state.db")
        self.auth = AuthManager(self.store, static_bearer_token="legacy-secret", idle_timeout_seconds=1800)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cookie_session_csrf_and_idle_expiry(self) -> None:
        self.auth.create_or_update_user("admin", "supersecure123")
        raw_session, payload = self.auth.login("admin", "supersecure123", now_ts=1000.0)
        cookie_hdr = f"{SESSION_COOKIE_NAME}={raw_session}"
        csrf = payload["csrf_token"]

        set_cookie = build_session_cookie_header(raw_session)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("Secure", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)

        # GET succeeds without CSRF
        principal, status, _ = self.auth.authenticate_request(
            authorization_header=None, cookie_header=cookie_hdr, csrf_header=None, is_mutation=False, now_ts=1100.0
        )
        self.assertEqual(status, 200)
        self.assertEqual(principal.actor, "admin")

        # POST without CSRF is rejected
        principal, status, err = self.auth.authenticate_request(
            authorization_header=None, cookie_header=cookie_hdr, csrf_header=None, is_mutation=True, now_ts=1200.0
        )
        self.assertIsNone(principal)
        self.assertEqual(status, 403)
        self.assertIn(CSRF_HEADER_NAME, err)

        # POST with valid CSRF succeeds
        principal, status, _ = self.auth.authenticate_request(
            authorization_header=None, cookie_header=cookie_hdr, csrf_header=csrf, is_mutation=True, now_ts=1200.0
        )
        self.assertEqual(status, 200)
        self.assertEqual(principal.auth_method, "session_cookie")

        # Expired after idle timeout
        principal, status, _ = self.auth.authenticate_request(
            authorization_header=None, cookie_header=cookie_hdr, csrf_header=None, is_mutation=False, now_ts=5000.0
        )
        self.assertIsNone(principal)
        self.assertEqual(status, 401)

    def test_bearer_and_revocable_api_tokens(self) -> None:
        # Legacy static token still works
        principal, status, _ = self.auth.authenticate_request(
            authorization_header="Bearer legacy-secret",
            cookie_header=None,
            csrf_header=None,
            is_mutation=True,
        )
        self.assertEqual(status, 200)
        self.assertEqual(principal.auth_method, "static_bearer")

        # Named revocable token
        raw_tok, meta = self.auth.create_api_token("ci-bot")
        principal, status, _ = self.auth.authenticate_request(
            authorization_header=f"Bearer {raw_tok}",
            cookie_header=None,
            csrf_header=None,
            is_mutation=True,
        )
        self.assertEqual(status, 200)
        self.assertEqual(principal.actor, "token:ci-bot")
        self.assertEqual(len(self.auth.list_api_tokens()), 1)

        # Revoke token
        self.assertTrue(self.auth.revoke_api_token(meta["id"]))
        principal, status, _ = self.auth.authenticate_request(
            authorization_header=f"Bearer {raw_tok}",
            cookie_header=None,
            csrf_header=None,
            is_mutation=False,
        )
        self.assertIsNone(principal)
        self.assertEqual(status, 403)


class TestHostCtl(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = HostCtlConfig(
            socket_path=self.root / "hostctl.sock",
            system_root=self.root / "sysroot",
            networkd_dir=self.root / "networkd",
            deployments_etc_dir=self.root / "deployments",
            allowed_uids=(os.getuid(),),
        )
        self.dispatcher = HostCtlDispatcher(self.cfg)

    def tearDown(self) -> None:
        self._tmp.cleanup()


    def test_apt_rollback_spec_and_journal_logs_allowlist(self) -> None:
        from smoothllm.hostctl import HostCtlConfig, HostCtlDispatcher, validate_apt_package_spec

        self.assertEqual(
            validate_apt_package_spec("smoothllm-backend-radiance=2.10.1-1"),
            "smoothllm-backend-radiance=2.10.1-1",
        )
        self.assertEqual(
            validate_apt_package_spec("smooth-radiance=2.10.1-1"),
            "smooth-radiance=2.10.1-1",
        )
        with self.assertRaises(PermissionError):
            validate_apt_package_spec("bash=5.2")
        with self.assertRaises(ValueError):
            validate_apt_package_spec("smoothllm-backend-radiance=2.10.1;rm -rf /")

        disp = HostCtlDispatcher(HostCtlConfig())
        rb = disp.dispatch(
            {
                "action": "apt",
                "subaction": "rollback",
                "packages": ["smoothllm-backend-radiance=2.10.1-1"],
                "dry_run": True,
            }
        )
        self.assertTrue(rb["ok"])
        self.assertIn("--allow-downgrades", rb["argv"])

        jl = disp.dispatch(
            {"action": "journal_logs", "unit": "smoothllm-deploy@primary.service", "lines": 50, "dry_run": True}
        )
        self.assertTrue(jl["ok"])
        self.assertEqual(jl["argv"][:4], ["journalctl", "-u", "smoothllm-deploy@primary.service", "-n"])

        with self.assertRaises(PermissionError):
            disp.dispatch({"action": "journal_logs", "unit": "sshd.service", "dry_run": True})

    def test_allowlist_and_injection_rejections(self) -> None:
        # Allowlisted unit dry_run succeeds
        res = self.dispatcher.dispatch(
            {"action": "systemctl", "subaction": "restart", "unit": "smoothllm-deploy@qwen4.service", "dry_run": True}
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["argv"], ["systemctl", "restart", "smoothllm-deploy@qwen4.service"])

        # Allowlisted aimee-native unit succeeds
        res2 = self.dispatcher.dispatch(
            {"action": "systemctl", "subaction": "stop", "unit": "smoothllm-aimee-native@qwen4.service", "dry_run": True}
        )
        self.assertTrue(res2["ok"])

        # Allowlisted persistent ngram unit and rad_tune dry_run succeed
        res_ngram = self.dispatcher.dispatch(
            {"action": "systemctl", "subaction": "start", "unit": "smoothllm-radiance-ngram.service", "dry_run": True}
        )
        self.assertTrue(res_ngram["ok"])

        rt = self.dispatcher.dispatch({"action": "rad_tune", "arch": "gfx1100", "dry_run": True})
        self.assertTrue(rt["ok"])
        self.assertEqual(rt["arch"], "gfx1100")
        with self.assertRaises(ValueError):
            self.dispatcher.dispatch({"action": "rad_tune", "arch": "gfx1100;id", "dry_run": True})

        # Non-allowlisted unit rejected
        with self.assertRaises(PermissionError):
            self.dispatcher.dispatch({"action": "systemctl", "subaction": "stop", "unit": "sshd.service"})

        # Shell metacharacters rejected
        with self.assertRaises(ValueError):
            self.dispatcher.dispatch(
                {"action": "systemctl", "subaction": "start", "unit": "radiance.service;id"}
            )

        # Path traversal in networkd rejected
        with self.assertRaises(ValueError):
            self.dispatcher.dispatch(
                {"action": "network_write", "filename": "../10-evil.network", "content": "[Match]\n"}
            )

        # Non-allowlisted APT package rejected
        with self.assertRaises(PermissionError):
            self.dispatcher.dispatch({"action": "apt", "subaction": "install", "packages": ["curl"]})

        # Allowlisted backend/Aimee package dry_run succeeds
        apt_res = self.dispatcher.dispatch(
            {
                "action": "apt",
                "subaction": "install",
                "packages": ["smoothllm-backend-radiance-r3d", "smoothllm-aimee-native"],
                "dry_run": True,
            }
        )
        self.assertTrue(apt_res["ok"])

    def test_unix_socket_roundtrip_and_peercred(self) -> None:
        server = HostCtlServer(self.cfg)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = HostCtlClient(self.cfg.socket_path)
            self.assertTrue(client.is_available())
            pong = client.call({"action": "ping"})
            self.assertTrue(pong["ok"])
            self.assertEqual(pong["service"], "smoothllm-hostctl")

            spec_res = client.call(
                {
                    "action": "write_deployment_spec",
                    "deployment_id": "dep-demo",
                    "files": {"env": "PORT=8081\n"},
                }
            )
            self.assertTrue(spec_res["ok"])
            self.assertTrue((self.cfg.deployments_etc_dir / "dep-demo/env").is_file())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_write_deployment_spec_renders_systemd_env_and_aimee_slots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = HostCtlConfig(
                deployments_etc_dir=root / "etc/smoothllm/deployments",
                aimee_native_etc_dir=root / "etc/smoothllm/aimee-native",
                aimee_slots_dir=root / "var/lib/smoothllm/aimee-native/slots",
            )
            disp = HostCtlDispatcher(cfg)
            res = disp.dispatch(
                {
                    "action": "write_deployment_spec",
                    "deployment_id": "dep-llama1",
                    "files": {},
                    "argv": ["/usr/bin/llama-server", "-m", "/var/lib/smoothllm/models/qwen4.gguf", "--port", "8081"],
                    "env": {"GGML_BACKEND_SEARCH_PATH": "/usr/lib/smoothllm/llamacpp"},
                    "aimee_native": {
                        "enabled": True,
                        "argv": [
                            "/usr/bin/aimee-native",
                            "serve-llamacpp",
                            "--model",
                            "qwen4-35b-a3b",
                            "--slot-save-dir",
                            "/var/lib/smoothllm/aimee-native/slots/dep-llama1",
                        ],
                        "env": {"AIMEE_CLIENT_PROFILE_DIR": "/var/lib/smoothllm/aimee-client"},
                    },
                }
            )
            self.assertTrue(res["ok"])
            dep_env = (cfg.deployments_etc_dir / "dep-llama1.env").read_text(encoding="utf-8")
            self.assertIn('GGML_BACKEND_SEARCH_PATH="/usr/lib/smoothllm/llamacpp"', dep_env)
            self.assertIn('SMOOTHLLM_EXEC_ARGV="/usr/bin/llama-server -m /var/lib/smoothllm/models/qwen4.gguf --port 8081"', dep_env)
            an_env = (cfg.aimee_native_etc_dir / "dep-llama1.env").read_text(encoding="utf-8")
            self.assertIn('AIMEE_CLIENT_PROFILE_DIR="/var/lib/smoothllm/aimee-client"', an_env)
            self.assertIn('AIMEE_NATIVE_ARGS="serve-llamacpp --model qwen4-35b-a3b --slot-save-dir /var/lib/smoothllm/aimee-native/slots/dep-llama1"', an_env)
            self.assertTrue((cfg.aimee_slots_dir / "dep-llama1").is_dir())

            # Reject shell metacharacters in argv or invalid env keys
            with self.assertRaises(ValueError):
                disp.dispatch(
                    {
                        "action": "write_deployment_spec",
                        "deployment_id": "dep-bad",
                        "argv": ["/usr/bin/llama-server", ";rm -rf /"],
                    }
                )
            with self.assertRaises(ValueError):
                disp.dispatch(
                    {
                        "action": "write_deployment_spec",
                        "deployment_id": "dep-bad",
                        "argv": ["/usr/bin/llama-server"],
                        "env": {"bad-key": "1"},
                    }
                )

            # Reject forbidden HSA_OVERRIDE_GFX_VERSION / LD_PRELOAD env overrides (ADR-0003 / ADR-0006)
            with self.assertRaises(PermissionError):
                disp.dispatch(
                    {
                        "action": "write_deployment_spec",
                        "deployment_id": "dep-spoof",
                        "argv": ["/usr/bin/radiance"],
                        "env": {"HSA_OVERRIDE_GFX_VERSION": "11.0.0"},
                    }
                )

            # Disabling aimee_native cleans up stale aimee-native env file
            res_off = disp.dispatch(
                {
                    "action": "write_deployment_spec",
                    "deployment_id": "dep-llama1",
                    "argv": ["/usr/bin/llama-server", "--port", "8081"],
                    "aimee_native": None,
                }
            )
            self.assertTrue(res_off["ok"])
            self.assertFalse((cfg.aimee_native_etc_dir / "dep-llama1.env").exists())

            # Network remove & reconfigure dry-run allowlist checks
            net_rm = disp.dispatch(
                {"action": "network_remove", "filename": "05-smoothllm-eth0.network", "dry_run": True}
            )
            self.assertTrue(net_rm["ok"])
            net_reconf = disp.dispatch(
                {"action": "network_reconfigure", "interface": "eth0", "dry_run": True}
            )
            self.assertTrue(net_reconf["ok"])


class TestAimeeCore(unittest.TestCase):
    def test_all_six_canonical_models_match_default_on(self) -> None:
        self.assertEqual(len(SUPPORTED_AIMEE_MODELS), 8)
        cases = [
            ("gemma4-e2b", {"architecture": "gemma4", "num_hidden_layers": 35, "hidden_size": 1536}),
            ("gemma4-e4b", {"architecture": "gemma4", "num_hidden_layers": 42, "hidden_size": 2560}),
            ("gemma4-12b", {"architecture": "gemma4", "num_hidden_layers": 48, "hidden_size": 3840}),
            ("gemma4-26b", {"architecture": "gemma4", "num_local_experts": 16}),
            ("qwen3-8-27b", {"architecture": "qwen3_8", "num_hidden_layers": 64, "hidden_size": 5120, "has_gated_deltanet": True}),
            ("qwen4-35b-a3b", {"architecture": "qwen4exp", "num_local_experts": 128, "has_gated_deltanet": True}),
            ("muse-glimmer-1.5-30b", {"architecture": "muse_glimmer", "num_local_experts": 64}),
            ("nemochonk-nano-95b", {"architecture": "nemochonk", "num_local_experts": 128, "has_gated_deltanet": True}),
        ]
        for expected_id, meta in cases:
            m = match_aimee_native_model(meta, aimee_native_installed=True, engine_id="radiance")
            self.assertTrue(m.supported, expected_id)
            self.assertEqual(m.adapter_id, expected_id)
            self.assertTrue(m.default_enabled)

        unsupported = match_aimee_native_model({"architecture": "llama", "num_hidden_layers": 32})
        self.assertFalse(unsupported.supported)
        self.assertFalse(unsupported.default_enabled)
        self.assertIn("Gemma4", unsupported.reason)

    def test_mtls_profile_strict_0600_non_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "aimee-client"
            (pdir / "tls").mkdir(parents=True)
            for rel in ("remote.conf", "tls/client.crt", "tls/client.key", "remote-ca.pem"):
                fp = pdir / rel
                fp.write_text("placeholder\n", encoding="utf-8")
                os.chmod(fp, 0o600)

            ok = verify_mtls_profile_dir(pdir)
            self.assertTrue(ok["enrolled"])
            self.assertTrue(ok["secure"])

            # Loosen key permissions -> must fail
            os.chmod(pdir / "tls/client.key", 0o644)
            bad = verify_mtls_profile_dir(pdir)
            self.assertFalse(bad["secure"])
            self.assertTrue(any("0600" in i for i in bad["issues"]))

    def test_bridge_specs_across_three_engines(self) -> None:
        pol = AimeeNativePolicy.from_dict({}, default_enabled=True)
        for engine, subcmd in (("radiance", "serve-radiance"), ("llamacpp", "serve-llamacpp")):
            spec = build_aimee_native_bridge_spec(
                deployment_id="dep-1",
                engine_id=engine,
                adapter_id="qwen4-35b-a3b",
                upstream_port=8081,
                policy=pol,
            )
            self.assertIn(subcmd, spec["argv"])
            self.assertTrue(spec["stop_before_engine"])
            self.assertEqual(spec["binds_to"], "smoothllm-deploy@dep-1.service")

    def test_hostctl_aimee_enroll_uses_embedded_installer_and_never_puts_secret_in_argv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = root / "aimee-embedded-install"
            installer.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            installer.chmod(0o755)
            pdir = root / "aimee-client"
            cfg = HostCtlConfig(
                aimee_client_dir=pdir,
                aimee_embedded_installer=installer,
                aimee_cli_bin=root / "aimee",
            )
            disp = HostCtlDispatcher(cfg)
            secret = "one-time-secret-token-xyz"
            res = disp.dispatch(
                {
                    "action": "aimee_enroll",
                    "mode": "remote",
                    "endpoint_host": "aimee.lan",
                    "endpoint_port": 8743,
                    "profile_dir": str(pdir),
                    "invitation_token": secret,
                    "dry_run": True,
                }
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["installer_used"])
            self.assertEqual(res["argv"][:4], [str(installer), "hookup", "--smoothllm", "--non-interactive"])
            self.assertIn("--invitation-stdin", res["argv"])
            self.assertNotIn(secret, " ".join(res["argv"]))

            # Fallback when embedded installer is absent uses real `aimee remote set --token-stdin`
            cfg_fallback = HostCtlConfig(
                aimee_client_dir=pdir,
                aimee_embedded_installer=root / "missing-installer",
                aimee_cli_bin=root / "aimee",
            )
            res_fb = HostCtlDispatcher(cfg_fallback).dispatch(
                {
                    "action": "aimee_enroll",
                    "mode": "remote",
                    "endpoint_host": "aimee.lan",
                    "endpoint_port": 8743,
                    "profile_dir": str(pdir),
                    "invitation_token": secret,
                    "dry_run": True,
                }
            )
            self.assertTrue(res_fb["ok"])
            self.assertFalse(res_fb["installer_used"])
            self.assertEqual(res_fb["argv"], [str(root / "aimee"), "remote", "set", "https://aimee.lan:8743", "--token-stdin"])
            self.assertNotIn(secret, " ".join(res_fb["argv"]))

            # aimee_embedded_install allowlisted dry_run & injection rejection
            inst = disp.dispatch(
                {
                    "action": "aimee_embedded_install",
                    "from_image": "ghcr.io/rakuensoftware/aimee:testing",
                    "upstream_host": "aimee.lan",
                    "upstream_port": 8743,
                    "dry_run": True,
                }
            )
            self.assertTrue(inst["ok"])
            self.assertIn("--smoothllm", inst["argv"])
            self.assertIn("--from-image", inst["argv"])
            self.assertIn("https://aimee.lan:8743", inst["argv"])

            with self.assertRaises(ValueError):
                disp.dispatch(
                    {
                        "action": "aimee_embedded_install",
                        "from_image": "ghcr.io/rakuensoftware/aimee:testing;id",
                        "dry_run": True,
                    }
                )


if __name__ == "__main__":
    unittest.main()
