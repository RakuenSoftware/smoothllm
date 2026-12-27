"""Validation tests for Debian packaging, APT pin alignment, backend manifests, and systemd/nginx."""

from __future__ import annotations

import json
import subprocess
import tempfile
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

        root_license = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Apache License", root_license)
        self.assertIn("Version 2.0", root_license)
        self.assertTrue((REPO_ROOT / "NOTICE").is_file())
        self.assertTrue((REPO_ROOT / "LICENSES/AGPL-3.0-only.txt").is_file())

        root_copyright = (REPO_ROOT / "debian/copyright").read_text(encoding="utf-8")
        self.assertIn("License: Apache-2.0", root_copyright)
        self.assertIn("License: AGPL-3.0-only", root_copyright)

        ui_copyright = (REPO_ROOT / "debian/smoothllm-ui.copyright").read_text(encoding="utf-8")
        self.assertIn("Apache-2.0", ui_copyright)
        self.assertIn("AGPL-3.0-only", ui_copyright)
        self.assertIn("@rakuensoftware/smoothgui", ui_copyright)
        self.assertIn("https://github.com/RakuenSoftware/smoothgui", ui_copyright)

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
            "scripts/setup-nvidia-drivers.sh",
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

    def test_backend_assembly_rejects_empty_and_invalid_payloads(self) -> None:
        script = str(REPO_ROOT / "packaging/build-backends.sh")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            output = root / "out"
            base_cmd = ["bash", script, "--component", "aimee", "--out-dir", str(output)]

            no_payload = subprocess.run(base_cmd, capture_output=True, text=True)
            self.assertNotEqual(no_payload.returncode, 0)
            self.assertIn("--payload-dir is required", no_payload.stderr)

            (root / "smoothllm-aimee-cli").mkdir()
            empty_payload = subprocess.run(base_cmd + ["--payload-dir", temp_dir], capture_output=True, text=True)
            self.assertNotEqual(empty_payload.returncode, 0)
            self.assertIn("missing native executable /usr/bin/aimee", empty_payload.stderr)

            # Non-ELF text file masquerading as executable must also be rejected.
            fake_bin = root / "smoothllm-aimee-cli/usr/bin/aimee"
            fake_bin.parent.mkdir(parents=True, exist_ok=True)
            fake_bin.write_text("#!/bin/sh\necho fake\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            non_elf = subprocess.run(base_cmd + ["--payload-dir", temp_dir], capture_output=True, text=True)
            self.assertNotEqual(non_elf.returncode, 0)
            self.assertIn("missing native executable /usr/bin/aimee", non_elf.stderr)

            # Real ELF header without upstream license files must be rejected.
            fake_bin.write_bytes(b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 56)
            fake_bin.chmod(0o755)
            no_lic = subprocess.run(base_cmd + ["--payload-dir", temp_dir], capture_output=True, text=True)
            self.assertNotEqual(no_lic.returncode, 0)
            self.assertIn("missing upstream license material", no_lic.stderr)
            self.assertFalse(output.exists())

            # Isolated runtime (therock) must reject files outside /opt/smoothllm/therock.
            tr_root = root / "smoothllm-rocm-therock"
            for rel in (
                "opt/smoothllm/therock/bin/rocminfo",
                "opt/smoothllm/therock/lib/libamdhip64.so",
                "opt/smoothllm/therock/lib/libhsa-runtime64.so",
            ):
                fp = tr_root / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 56)
                fp.chmod(0o755)
            leak = tr_root / "etc/ld.so.conf.d/therock.conf"
            leak.parent.mkdir(parents=True, exist_ok=True)
            leak.write_text("/opt/smoothllm/therock/lib\n", encoding="utf-8")
            tr_cmd = [
                "bash",
                script,
                "--component",
                "therock",
                "--out-dir",
                str(output),
                "--payload-dir",
                temp_dir,
            ]
            tr_res = subprocess.run(tr_cmd, capture_output=True, text=True)
            self.assertNotEqual(tr_res.returncode, 0)
            self.assertIn("unexpected file outside isolated prefix", tr_res.stderr)

    def test_ui_smoothgui_scaffold_manifests_valid(self) -> None:
        self.assertTrue((REPO_ROOT / "ui-smoothgui/package-lock.json").is_file())
        pkg = json.loads((REPO_ROOT / "ui-smoothgui/package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["name"], "@rakuensoftware/smoothllm-ui")
        self.assertIn("typecheck", pkg["scripts"])
        self.assertIn("test", pkg["scripts"])
        tsconfig = json.loads((REPO_ROOT / "ui-smoothgui/tsconfig.json").read_text(encoding="utf-8"))
        self.assertTrue(tsconfig["compilerOptions"]["strict"])

        ci_wf = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        release_wf = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("npm test", ci_wf)
        self.assertIn("npm test", release_wf)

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
        self.assertIn("server 127.0.0.1:8420;", nginx)
        self.assertIn("proxy_pass http://smoothllm_admin;", nginx)
        self.assertIn("location = /api/v1/events", nginx)
        self.assertIn("proxy_buffering off;", nginx)
        self.assertIn("proxy_read_timeout 3600s;", nginx)

        dpm_script = REPO_ROOT / "packaging/tuned/profiles/smoothllm-performance/script.sh"
        self.assertTrue(dpm_script.is_file())
        subprocess.run(["bash", "-n", str(dpm_script)], check=True)

    def test_apt_keyrings_bundled_in_debian_packaging(self) -> None:
        self.assertTrue((REPO_ROOT / "packaging/keys/smooth-archive-keyring.gpg").is_file())
        self.assertTrue((REPO_ROOT / "packaging/keys/amd-rocm.gpg").is_file())
        self.assertTrue((REPO_ROOT / "packaging/keys/nvidia-cuda.gpg").is_file())
        rules = (REPO_ROOT / "debian/rules").read_text(encoding="utf-8")
        self.assertIn("etc/apt/keyrings/smooth-archive-keyring.gpg", rules)
        self.assertIn("usr/share/keyrings/amd-rocm-archive-keyring.gpg", rules)
        self.assertIn("usr/share/keyrings/cuda-archive-keyring.gpg", rules)
        self.assertIn("debian/smoothllm-ui/usr/share/doc/smoothllm-ui/LICENSE", rules)
        self.assertIn("dh_compress -XLICENSE", rules)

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
        self.assertIn("LimitMEMLOCK=infinity", deploy_unit)
        self.assertIn("LimitNOFILE=65536", deploy_unit)
        self.assertIn("-/run/radiance-ngram", deploy_unit)

        ngram_unit = (REPO_ROOT / "packaging/systemd/smoothllm-radiance-ngram.service").read_text(encoding="utf-8")
        self.assertIn("huge=within_size", ngram_unit)
        self.assertIn("LOCK_SH", ngram_unit)
        self.assertIn("LimitMEMLOCK=infinity", ngram_unit)

        compile_sh = (REPO_ROOT / "packaging/compile-backend.sh").read_text(encoding="utf-8")
        self.assertIn("-DGGML_HIP_GRAPHS=ON", compile_sh)
        self.assertIn("-DGGML_HIP_ROCWMMA_FATTN=ON", compile_sh)
        self.assertIn("-DGGML_CUDA_GRAPHS=ON", compile_sh)
        self.assertIn("-DGGML_CUDA_FA_ALL_QUANTS=ON", compile_sh)

        aimee_unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-native@.service").read_text(encoding="utf-8")
        self.assertIn("ExecStart=/usr/bin/aimee-native --root /var/lib/smoothllm/aimee-native $AIMEE_NATIVE_ARGS", aimee_unit)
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
        for component in ("aimee", "aimee-native"):
            manifest = json.loads((REPO_ROOT / f"packaging/backends/{component}.json").read_text(encoding="utf-8"))
            self.assertIn("THIRD_PARTY_NOTICES.md", manifest["license_files"])



    def test_compile_backend_plan_only_all_six_components(self) -> None:
        script = REPO_ROOT / "packaging/compile-backend.sh"
        self.assertTrue(script.is_file())
        for comp in ("llamacpp", "radiance", "smoothinfer", "aimee", "aimee-native", "therock"):
            proc = subprocess.run(
                [str(script), "--component", comp, "--plan-only"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"{comp}: {proc.stderr}")
            plan = json.loads(proc.stdout)
            self.assertEqual(plan["component"], comp)
            self.assertEqual(len(plan["upstream_commit"]), 40)
            self.assertGreaterEqual(len(plan["packages"]), 1)
            if comp == "therock":
                self.assertIn("gfx906", plan["therock_targets"])
                self.assertIn("gfx1100", plan["therock_targets"])
                self.assertIn("gfx1201", plan["therock_targets"])
                self.assertIn("smoothllm-rocm-therock", plan["packages"])
                self.assertIn("smoothllm-rocm-therock-gfx906", plan["packages"])
            if comp == "radiance":
                self.assertEqual(plan["upstream_repo"], "https://github.com/RakuenSoftware/smooth-radiance")
                self.assertEqual(plan["upstream_commit"], "e125ba63c258f7bf8fbc2889cc50468dbc8c5357")
            if comp == "aimee":
                self.assertEqual(plan["upstream_repo"], "https://github.com/RakuenSoftware/aimee")
                self.assertEqual(plan["upstream_commit"], "a2013a488b9c14cb589e733ce26e019deecbaa09")
            if comp == "aimee-native":
                self.assertEqual(plan["upstream_repo"], "https://github.com/RakuenSoftware/aimee-native")
                self.assertEqual(plan["upstream_commit"], "a2e924afe6dbd03d4628af9d10e7399acfd51fdc")
            if comp == "smoothinfer":
                self.assertEqual(plan["upstream_repo"], "https://github.com/RakuenSoftware/Smoothinfer")
                self.assertEqual(plan["upstream_commit"], "b4d18a765ea4e6768cbf734a9c60ac02c9dda789")
                self.assertIn("smoothllm-backend-smoothinfer-hip", plan["packages"])
                self.assertIn("smoothllm-backend-smoothinfer-xdna", plan["packages"])

    def test_gateway_service_and_nginx_streaming_v1_route(self) -> None:
        gw_unit = (REPO_ROOT / "packaging/systemd/smoothllm-gateway.service").read_text(encoding="utf-8")
        self.assertIn("/usr/bin/smoothllm-gateway", gw_unit)
        self.assertIn("User=smoothllm-admin", gw_unit)
        nginx = (REPO_ROOT / "packaging/nginx/smoothllm-admin.conf").read_text(encoding="utf-8")
        self.assertIn("upstream smoothllm_gateway", nginx)
        self.assertIn("server 127.0.0.1:8421;", nginx)
        self.assertIn("keepalive 32;", nginx)
        self.assertIn("location /v1/", nginx)
        self.assertIn("proxy_pass http://smoothllm_gateway;", nginx)
        self.assertIn("tcp_nodelay on;", nginx)
        self.assertIn("proxy_buffering off;", nginx)

    def test_aimee_embedded_service_nginx_and_compile_wiring(self) -> None:
        unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-server.service").read_text(encoding="utf-8")
        self.assertIn("AIMEE_DEPLOYMENT_PROFILE=embedded", unit)
        self.assertIn("AIMEE_WFE_ENGINE=off", unit)
        self.assertIn("AIMEE_WEB_BIND=127.0.0.1:8444", unit)
        self.assertIn("AIMEE_WEB_NO_TLS=1", unit)
        self.assertIn("AIMEE_WEB_BASE_PATH=/aimee-app", unit)
        self.assertIn("ExecStart=/usr/bin/aimee-embedded-entrypoint", unit)
        self.assertIn("LimitSTACK=67108864", unit)
        self.assertIn("LimitCORE=0", unit)

        for conf_rel in ("packaging/nginx/smoothllm-admin.conf", "docker/nginx-container.conf"):
            conf = (REPO_ROOT / conf_rel).read_text(encoding="utf-8")
            self.assertIn("location = /_smoothllm_auth_verify", conf, conf_rel)
            self.assertIn("auth_request /_smoothllm_auth_verify;", conf, conf_rel)
            self.assertIn("X-Aimee-Forwarded-User $smoothllm_auth_user;", conf, conf_rel)
            self.assertIn("include /etc/smoothllm/nginx-aimee-proxy-secret.conf*;", conf, conf_rel)
            self.assertIn("location = /aimee-app", conf, conf_rel)
            self.assertIn("location /aimee-app/", conf, conf_rel)
            self.assertIn("upstream smoothllm_aimee_web", conf, conf_rel)
            self.assertIn("server 127.0.0.1:8444;", conf, conf_rel)
            self.assertIn("proxy_pass http://smoothllm_aimee_web/;", conf, conf_rel)
            self.assertIn("tcp_nodelay on;", conf, conf_rel)

        manifest = json.loads((REPO_ROOT / "packaging/backends/aimee.json").read_text(encoding="utf-8"))
        srv_pkg = next(p for p in manifest["packages"] if p["name"] == "smoothllm-aimee-server")
        self.assertEqual(srv_pkg["deployment_profile"], "embedded")
        self.assertEqual(srv_pkg["web_base_path"], "/aimee-app")
        self.assertEqual(srv_pkg["ports"]["web_ui"], 8444)
        self.assertEqual(srv_pkg["installer"], "/usr/bin/aimee-embedded-install")
        self.assertIn("/usr/bin/aimee-embedded", srv_pkg["binaries"])
        self.assertEqual(srv_pkg["embedded_socket"], "/var/lib/aimee/aimee-http.sock")
        self.assertEqual(srv_pkg["local_transport"], "unix")

        compile_sh = (REPO_ROOT / "packaging/compile-backend.sh").read_text(encoding="utf-8")
        self.assertIn("install-embedded.sh", compile_sh)
        self.assertIn("--smoothllm", compile_sh)
        self.assertIn("../aimee-embedded", compile_sh)
        self.assertIn('rm -f "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/bin/aimee"', compile_sh)
        subprocess.run(["bash", "-n", str(REPO_ROOT / "packaging/compile-backend.sh")], check=True)



    def test_os_kernel_tuning_for_aimee_aimee_native_and_smoothinfer(self) -> None:
        # SmoothKernel 7.4+ inference config fragment (NPU accel + opt-in shmem/tmpfs hugepages + P2P)
        frag = (REPO_ROOT / "packaging/kernel/smoothllm-inference.fragment").read_text(encoding="utf-8")
        for line in (
            "CONFIG_DRM_ACCEL=y",
            "CONFIG_DRM_ACCEL_AMDXDNA=m",
            "CONFIG_DRM_ACCEL_IVPU=m",
            "CONFIG_TRANSPARENT_HUGEPAGE_SHMEM_HUGE_ADVISE=y",
            "CONFIG_TRANSPARENT_HUGEPAGE_TMPFS_HUGE_ADVISE=y",
            "CONFIG_PCI_P2PDMA=y",
            "CONFIG_HSA_AMD_P2P=y",
            "CONFIG_SCHED_BORE=y",
        ):
            self.assertIn(line, frag)

        # Baseline OS sysctl drop-in
        sysctl = (REPO_ROOT / "packaging/sysctl/98-smoothllm-inference.conf").read_text(encoding="utf-8")
        for token in (
            "vm.max_map_count = 1048576",
            "net.core.somaxconn = 4096",
            "net.unix.max_dgram_qlen = 512",
            "net.ipv4.tcp_slow_start_after_idle = 0",
            "fs.inotify.max_user_watches = 524288",
            "fs.aio-max-nr = 1048576",
        ):
            self.assertIn(token, sysctl)

        # TuneD performance profile reversible kernel tuning (guardrails still verified by test_profiles.py)
        tuned_perf = (REPO_ROOT / "packaging/tuned/profiles/smoothllm-performance/tuned.conf").read_text(encoding="utf-8")
        for token in (
            "kernel.numa_balancing=0",
            "kernel.sched_autogroup_enabled=0",
            "vm.compaction_proactiveness=0",
            "vm.stat_interval=10",
        ):
            self.assertIn(token, tuned_perf)

        # Udev rules: NPU /dev/accel/* least-privilege access + NVMe direct blk-mq scheduler
        compute_rules = (REPO_ROOT / "packaging/udev/70-smoothllm-compute.rules").read_text(encoding="utf-8")
        self.assertIn('SUBSYSTEM=="accel", KERNEL=="accel*", GROUP="render", MODE="0660"', compute_rules)
        nvme_rules = (REPO_ROOT / "packaging/udev/72-smoothllm-nvme.rules").read_text(encoding="utf-8")
        self.assertIn('ATTR{queue/scheduler}="none"', nvme_rules)
        self.assertNotIn("ATTR{queue/read_ahead_kb}", nvme_rules)

        # Systemd scheduling & runtime tuning for all 3 programs + gateway
        aimee_srv = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-server.service").read_text(encoding="utf-8")
        for token in ("Environment=GOGC=200", "Environment=GOMEMLIMIT=1GiB", "LimitNOFILE=65536", "OOMScoreAdjust=-200"):
            self.assertIn(token, aimee_srv)
        an_unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-native@.service").read_text(encoding="utf-8")
        for token in ("LimitNOFILE=65536", "LimitMEMLOCK=infinity", "Nice=-5", "CPUWeight=200", "/run/smoothllm"):
            self.assertIn(token, an_unit)
        dep_unit = (REPO_ROOT / "packaging/systemd/smoothllm-deploy@.service").read_text(encoding="utf-8")
        for token in ("OOMScoreAdjust=-300", "CPUWeight=300", "IOWeight=300"):
            self.assertIn(token, dep_unit)

        # Reversible PCIe runtime PM in TuneD performance script
        tuned_script = (REPO_ROOT / "packaging/tuned/profiles/smoothllm-performance/script.sh").read_text(encoding="utf-8")
        self.assertIn("disable_accelerator_runtime_pm", tuned_script)
        self.assertIn("restore_accelerator_runtime_pm", tuned_script)
        self.assertIn("/sys/class/accel/accel[0-9]*", tuned_script)

        # Acyclic boot ordering: aimee-native-smoothinfer (:8001) starts after smoothinfer + smoothllm-aimee-server
        self.assertNotIn("aimee-native-smoothinfer.service", aimee_srv)
        an_si_unit = (REPO_ROOT / "packaging/systemd/aimee-native-smoothinfer.service").read_text(encoding="utf-8")
        self.assertIn("After=network-online.target smoothinfer.service smoothllm-aimee-server.service", an_si_unit)
        self.assertIn("--ingest-conversations", an_si_unit)
        self.assertIn("AIMEE_NATIVE_INGEST_CONVERSATIONS=1", an_si_unit)

        # Nginx TLS session cache, 64m body limit, and upstream socket keepalive in both templates
        for conf_rel in ("packaging/nginx/smoothllm-admin.conf", "docker/nginx-container.conf"):
            conf = (REPO_ROOT / conf_rel).read_text(encoding="utf-8")
            self.assertIn("ssl_session_cache shared:SSL:10m;", conf, conf_rel)
            self.assertIn("client_max_body_size 64m;", conf, conf_rel)
            self.assertIn("proxy_socket_keepalive on;", conf, conf_rel)

        # Build optimizations in compile-backend.sh
        compile_sh = (REPO_ROOT / "packaging/compile-backend.sh").read_text(encoding="utf-8")
        self.assertNotIn('EXTRA_C_FLAGS="-O2 -g0"', compile_sh)
        self.assertIn("server_native_history_accept_message_tool_sources", compile_sh)
        self.assertIn('-ldflags="-s -w"', compile_sh)
        self.assertIn("CARGO_PROFILE_RELEASE_PANIC=abort", compile_sh)
        self.assertIn("-DCMAKE_INTERPROCEDURAL_OPTIMIZATION=ON", compile_sh)
        self.assertIn("-DSI_WITH_HIP=ON", compile_sh)
        self.assertIn("-DSI_WITH_XDNA=ON", compile_sh)


    def test_embedded_uds_profile_dropin_and_persistent_gpu_caches_wired(self) -> None:
        prof = (REPO_ROOT / "packaging/profile.d/smoothllm-aimee.sh").read_text(encoding="utf-8")
        self.assertIn("AIMEE_EMBEDDED_SOCKET=/var/lib/aimee/aimee-http.sock", prof)
        self.assertIn('AIMEE_API_ENDPOINT="unix:${AIMEE_EMBEDDED_SOCKET}"', prof)
        install_list = (REPO_ROOT / "debian/smoothllm-tools.install").read_text(encoding="utf-8")
        self.assertIn("packaging/profile.d/smoothllm-aimee.sh etc/profile.d", install_list)
        postinst = (REPO_ROOT / "debian/smoothllm-tools.postinst").read_text(encoding="utf-8")
        for cache_dir in (
            "/var/lib/smoothllm/cache",
            "/var/lib/smoothllm/cache/mesa",
            "/var/lib/smoothllm/cache/comgr",
            "/var/lib/smoothllm/cache/cuda",
        ):
            self.assertIn(cache_dir, postinst)
        for unit in (
            "packaging/systemd/smoothinfer.service",
            "packaging/systemd/smoothllm-deploy@.service",
        ):
            u_txt = (REPO_ROOT / unit).read_text(encoding="utf-8")
            self.assertIn("MESA_SHADER_CACHE_DIR=/var/lib/smoothllm/cache/mesa", u_txt)
            self.assertIn("CUDA_CACHE_PATH=/var/lib/smoothllm/cache/cuda", u_txt)
        firstboot = (REPO_ROOT / "iso/hooks/firstboot.sh").read_text(encoding="utf-8")
        self.assertIn("/usr/bin/aimee-embedded", firstboot)
        self.assertIn("aimee-native-smoothinfer.service", firstboot)


    def test_release_workflow_packages_aimee_native_smoothinfer_for_smoothapt_and_iso(self) -> None:
        rel_yml = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        for needle in (
            "build-aimee:",
            "build-aimee-native:",
            "build-smoothinfer:",
            "assemble-iso-debs:",
            "debs_artifact: smoothllm-iso-debs",
            "name: backend-debs-aimee",
            "name: backend-debs-aimee-native",
            "name: backend-debs-smoothinfer",
            "actions/attest-build-provenance@v2",
            "softprops/action-gh-release@v2",
        ):
            self.assertIn(needle, rel_yml)
        prod_env = (REPO_ROOT / "iso/product.env").read_text(encoding="utf-8")
        self.assertIn("postgresql", prod_env)
        self.assertIn('ADMIN_EXTRA_GROUPS="render,video,aimee"', prod_env)
        aimee_manifest = json.loads((REPO_ROOT / "packaging/backends/aimee.json").read_text(encoding="utf-8"))
        srv_pkg = next(p for p in aimee_manifest["packages"] if p["name"] == "smoothllm-aimee-server")
        self.assertEqual(
            srv_pkg["binaries"],
            ["/usr/bin/aimee-embedded", "/usr/bin/aimee-server", "/usr/bin/aimee-runtime-web"],
        )


if __name__ == "__main__":
    unittest.main()
