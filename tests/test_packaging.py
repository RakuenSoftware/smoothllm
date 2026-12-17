"""Validation tests for Debian packaging, APT pin alignment, backend manifests, and systemd/nginx."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPackaging(unittest.TestCase):
    def test_debian_install_files_reference_existing_paths(self) -> None:
        for install_file in (
            REPO_ROOT / "debian/smoothllm-tools.install",
            REPO_ROOT / "debian/smoothllm-apt-config.install",
            REPO_ROOT / "debian/smoothllm-tuned-profiles.install",
        ):
            self.assertTrue(install_file.is_file(), f"missing {install_file}")
            for raw_line in install_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                src_rel = line.split()[0]
                self.assertTrue(
                    (REPO_ROOT / src_rel).exists(),
                    f"{install_file.name} references missing path: {src_rel}",
                )

    def test_debian_control_declares_expected_packages(self) -> None:
        control = (REPO_ROOT / "debian/control").read_text(encoding="utf-8")
        self.assertIn("Source: smoothllm", control)
        self.assertIn("Package: smoothllm-tools", control)
        self.assertIn("Package: smoothllm-tuned-profiles", control)
        self.assertIn("Package: smoothllm-apt-config", control)
        self.assertIn("smoothllm-ui", control)

    def test_apt_pins_block_every_forbidden_package_in_tuple(self) -> None:
        tuple_spec = json.loads((REPO_ROOT / "tuples/0.1-gfx1100.json").read_text(encoding="utf-8"))
        pins_text = (REPO_ROOT / "packaging/apt/90-smoothllm-pins.pref").read_text(encoding="utf-8")

        pinned_out: set[str] = set()
        for stanza in pins_text.strip().split("\n\n"):
            if "Pin-Priority: -1" in stanza:
                for line in stanza.splitlines():
                    if line.startswith("Package:"):
                        pinned_out.update(line.split(":", 1)[1].split())

        for forbidden in tuple_spec["forbidden_packages"]:
            self.assertIn(
                forbidden,
                pinned_out,
                f"Forbidden package '{forbidden}' in 0.1-gfx1100.json is not pinned to -1",
            )

    def test_scripts_pass_shell_syntax_check(self) -> None:
        for script in (
            "scripts/verify-apt-closure.sh",
            "scripts/smoke-test-compute.sh",
            "scripts/setup-rocm-keyring.sh",
            "scripts/setup-smoothapt-keyring.sh",
            "scripts/refresh-kernel-snapshot.sh",
            "scripts/qualify-vllm-rocm.sh",
            "packaging/build-backends.sh",
            "iso/post-install.sh",
        ):
            subprocess.run(["bash", "-n", str(REPO_ROOT / script)], check=True)
        subprocess.run(
            ["sh", "-n", str(REPO_ROOT / "debian/smoothllm-apt-config.postinst")],
            check=True,
        )
        subprocess.run(
            ["sh", "-n", str(REPO_ROOT / "debian/smoothllm-tools.postinst")],
            check=True,
        )

    def test_backend_and_aimee_manifests_pass_verification(self) -> None:
        subprocess.run(
            ["bash", str(REPO_ROOT / "packaging/build-backends.sh"), "--verify-only"],
            check=True,
        )

    def test_ui_smoothgui_scaffold_manifests_valid(self) -> None:
        pkg = json.loads((REPO_ROOT / "ui-smoothgui/package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["name"], "@rakuensoftware/smoothllm-ui")
        self.assertIn("typecheck", pkg["scripts"])
        tsconfig = json.loads((REPO_ROOT / "ui-smoothgui/tsconfig.json").read_text(encoding="utf-8"))
        self.assertTrue(tsconfig["compilerOptions"]["strict"])

    def test_admin_service_and_nginx_ports_avoid_llama_server_collision(self) -> None:
        unit = (REPO_ROOT / "packaging/systemd/smoothllm-admin.service").read_text(encoding="utf-8")
        self.assertIn("SMOOTHLLM_ADMIN_HOST=127.0.0.1", unit)
        self.assertIn("SMOOTHLLM_ADMIN_PORT=8420", unit)
        self.assertIn("SMOOTHLLM_ADMIN_EXTRA_ARGS", unit)
        self.assertIn("ReadWritePaths=/etc/smoothllm /var/lib/smoothllm /run/smoothllm", unit)
        self.assertIn("RuntimeDirectory=smoothllm", unit)
        self.assertIn("--ui-dir", unit)

        aimee_unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-native@.service").read_text(encoding="utf-8")
        self.assertIn("BindsTo=smoothllm-deploy@%i.service", aimee_unit)
        self.assertIn("User=smoothllm-aimee-native", aimee_unit)

        nginx = (REPO_ROOT / "packaging/nginx/smoothllm-admin.conf").read_text(encoding="utf-8")
        self.assertNotIn("listen 127.0.0.1:8080", nginx)
        self.assertIn("listen 443 ssl;", nginx)
        self.assertIn("http2 on;", nginx)
        self.assertIn("listen 80;", nginx)
        self.assertIn("http://127.0.0.1:8420", nginx)
        self.assertIn("location = /api/v1/events", nginx)
        self.assertIn("proxy_buffering off;", nginx)
        self.assertIn("proxy_read_timeout 3600s;", nginx)

        dpm_script = REPO_ROOT / "packaging/tuned/profiles/smoothllm-performance/script.sh"
        self.assertTrue(dpm_script.is_file())
        subprocess.run(["bash", "-n", str(dpm_script)], check=True)

    def test_apt_keyrings_bundled_in_debian_packaging(self) -> None:
        self.assertTrue((REPO_ROOT / "packaging/keys/smooth-archive-keyring.gpg").is_file())
        self.assertTrue((REPO_ROOT / "packaging/keys/amd-rocm.gpg").is_file())
        rules = (REPO_ROOT / "debian/rules").read_text(encoding="utf-8")
        self.assertIn("etc/apt/keyrings/smooth-archive-keyring.gpg", rules)
        self.assertIn("usr/share/keyrings/amd-rocm-archive-keyring.gpg", rules)



    def test_backend_manifests_have_unique_package_names_and_match_debian_install(self) -> None:
        seen: dict[str, str] = {}
        manifests = sorted((REPO_ROOT / "packaging/backends").glob("*.json"))
        self.assertEqual(len(manifests), 6)
        for p in manifests:
            data = json.loads(p.read_text(encoding="utf-8"))
            for pkg in data["packages"]:
                name = pkg["name"]
                self.assertNotIn(name, seen, f"Duplicate package {name} in {p.name} and {seen.get(name)}")
                seen[name] = p.name
        install_txt = (REPO_ROOT / "debian/smoothllm-tools.install").read_text(encoding="utf-8")
        for p in manifests:
            self.assertIn(f"packaging/backends/{p.name}", install_txt)

    def test_postinst_preserves_aimee_mtls_isolation_and_traversal(self) -> None:
        postinst = (REPO_ROOT / "debian/smoothllm-tools.postinst").read_text(encoding="utf-8")
        self.assertIn("0751 -o smoothllm-admin -g smoothllm-admin /var/lib/smoothllm", postinst)
        self.assertIn("0700 -o smoothllm-aimee-native -g smoothllm-aimee-native /var/lib/smoothllm/aimee-client", postinst)


    def test_systemd_units_split_exec_argv_and_preserve_slot_permissions(self) -> None:
        deploy_unit = (REPO_ROOT / "packaging/systemd/smoothllm-deploy@.service").read_text(encoding="utf-8")
        self.assertIn("ExecStart=/usr/bin/env $SMOOTHLLM_EXEC_ARGV", deploy_unit)
        self.assertNotIn("${SMOOTHLLM_EXEC_ARGV}", deploy_unit)
        self.assertIn("StateDirectoryMode=0751", deploy_unit)

        aimee_unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-native@.service").read_text(encoding="utf-8")
        self.assertIn("ExecStart=/usr/bin/aimee-native $AIMEE_NATIVE_ARGS", aimee_unit)
        self.assertNotIn("${AIMEE_NATIVE_ARGS}", aimee_unit)
        self.assertNotIn("StateDirectoryMode=0700", aimee_unit)

        control = (REPO_ROOT / "debian/control").read_text(encoding="utf-8")
        tools_stanza = control.split("Package: smoothllm-ui")[0]
        self.assertIn("adduser", tools_stanza)

        admin_unit = (REPO_ROOT / "packaging/systemd/smoothllm-admin.service").read_text(encoding="utf-8")
        self.assertNotIn("/etc/systemd/network", admin_unit)

        hostctl_unit = (REPO_ROOT / "packaging/systemd/smoothllm-hostctl.service").read_text(encoding="utf-8")
        self.assertIn("--allow-group smoothllm-admin", hostctl_unit)

        build_backends = (REPO_ROOT / "packaging/build-backends.sh").read_text(encoding="utf-8")
        self.assertIn('"NOTICE"', build_backends)
        self.assertIn('"THIRD_PARTY_NOTICES.md"', build_backends)

if __name__ == "__main__":
    unittest.main()
