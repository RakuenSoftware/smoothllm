#!/usr/bin/env bash
# Validate and assemble reproducible Debian packages for SmoothLLM native
# inference engines, Aimee / aimee-native, and isolated experimental runtimes
# from pinned manifests under packaging/backends/*.json (ADR-0003 / ADR-0007).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKENDS_DIR="${SCRIPT_DIR}/backends"
OUT_DIR="${SCRIPT_DIR}/out/backends"
PAYLOAD_DIR=""
VERIFY_DEBS_DIR=""
VERSION="${VERSION:-0.5.0}"
VALIDATE_ONLY=0
ONLY_STAGED=0
TARGET_COMPONENT=""

usage() {
  cat <<EOF
Usage: $(basename "$0") [--verify-only|--validate-only|--verify-debs <dir>|--payload-dir <dir>] [--only-staged] [--component <name>] [--version <ver>] [--out-dir <dir>]

Options:
  --verify-only         Validate all packaging/backends/*.json manifests without building .deb files.
  --validate-only       Alias for --verify-only.
  --verify-debs <dir>   Verify built .deb files in <dir> for license, notice, SPDX, payload, and isolation compliance.
  --payload-dir <dir>   Staged native build outputs: one filesystem tree per Debian package name.
                        Required when assembling packages; refuses to assemble doc-only .deb skeletons.
  --only-staged         Only assemble optional split plugin/target packages present in --payload-dir (base packages still required).
  --component <name>    Filter to a single component manifest.
  --version <ver>       Debian package version string (default: ${VERSION}).
  --out-dir <dir>       Output directory for built .deb packages (default: ${OUT_DIR}).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --verify-only|--validate-only)
      VALIDATE_ONLY=1
      shift
      ;;
    --verify-debs)
      VERIFY_DEBS_DIR="$2"
      shift 2
      ;;
    --payload-dir)
      PAYLOAD_DIR="$2"
      shift 2
      ;;
    --only-staged)
      ONLY_STAGED=1
      shift
      ;;
    --component)
      TARGET_COMPONENT="$2"
      shift 2
      ;;
    --version)
      VERSION="$2"
      shift 2
      ;;
    --out-dir)
      OUT_DIR="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

python3 - "${BACKENDS_DIR}" "${TARGET_COMPONENT}" <<'PY'
import json
import re
import sys
from pathlib import Path

backends_dir = Path(sys.argv[1])
target = sys.argv[2].strip()

manifests = sorted(backends_dir.glob("*.json"))
if not manifests:
    raise SystemExit(f"No backend manifests found in {backends_dir}")

expected_aimee_models = {
    "gemma4-e2b",
    "gemma4-e4b",
    "gemma4-12b",
    "gemma4-26b",
    "qwen3-8-27b",
    "qwen4-35b-a3b",
    "muse-glimmer-1.5-30b",
    "nemochonk-nano-95b",
    "inkling-2-mini",
}

seen_packages: dict[str, str] = {}
validated = 0
for path in manifests:
    data = json.loads(path.read_text(encoding="utf-8"))
    comp = data.get("component")
    if target and comp != target:
        continue
    tag = data.get("upstream_tag") or data.get("pinned_tag")
    commit = data.get("upstream_commit") or data.get("pinned_commit")
    for req in ("schema_version", "component", "upstream_repo", "license", "architecture", "packages"):
        if not data.get(req):
            raise SystemExit(f"{path.name}: missing required field '{req}'")
    if not tag or not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SystemExit(f"{path.name}: requires a pinned upstream tag/ref and a full 40-char commit SHA")
    if not isinstance(data["packages"], list) or not data["packages"]:
        raise SystemExit(f"{path.name}: packages must be a non-empty list")

    for pkg in data["packages"]:
        pkg_name = pkg.get("name")
        if not pkg_name:
            raise SystemExit(f"{path.name}: package entry missing 'name'")
        if pkg_name in seen_packages:
            raise SystemExit(
                f"{path.name}: duplicate Debian package name '{pkg_name}' (already defined in {seen_packages[pkg_name]})"
            )
        seen_packages[pkg_name] = path.name

    if data["license"] == "AGPL-3.0-only":
        isolated = data.get("agpl_isolated_packages") or data.get("agpl_isolated_package")
        if not isolated or not data.get("corresponding_source_url"):
            raise SystemExit(f"{path.name}: AGPL-3.0-only manifest must declare AGPL package isolation and corresponding_source_url")

    if comp == "aimee-native":
        if set(data.get("supported_models") or []) != expected_aimee_models:
            raise SystemExit(f"{path.name}: supported_models mismatch")
        if set(data.get("supported_engines") or []) != {"radiance", "llamacpp", "smoothinfer"}:
            raise SystemExit(f"{path.name}: supported_engines must cover radiance, llamacpp, smoothinfer")

    if comp == "smoothinfer":
        if data.get("install_prefix") != "/usr/lib/smoothllm/smoothinfer/backends":
            raise SystemExit(f"{path.name}: smoothinfer install_prefix must be /usr/lib/smoothllm/smoothinfer/backends")
        expected_formats = {"gguf", "safetensors", "rad", "basalt", "strata", "onnx", "pytorch"}
        if not expected_formats.issubset(set(data.get("supported_formats") or [])):
            raise SystemExit(f"{path.name}: smoothinfer supported_formats must cover all 7 universal formats")

    if comp in ("therock", "rocm-therock", "therock-gfx906", "rocm-therock-gfx906"):
        inv = data.get("isolation_invariants") or data.get("isolation_policy") or {}
        prefix = data.get("install_prefix") or inv.get("install_prefix")
        if prefix != "/opt/smoothllm/therock":
            raise SystemExit(f"{path.name}: TheRock install_prefix must be /opt/smoothllm/therock")
        targets = set(data.get("default_amdgpu_targets") or data.get("amdgpu_targets") or [])
        if "gfx906" not in targets or "gfx1100" not in targets:
            raise SystemExit(f"{path.name}: TheRock manifest must include at least gfx906 and gfx1100 targets")
        if inv.get("modifies_opt_rocm") is not False or inv.get("modifies_ld_so_conf") is not False:
            raise SystemExit(f"{path.name}: TheRock manifest must forbid modifying /opt/rocm or ld.so.conf")

    validated += 1
    print(f"OK: {path.name} ({comp} {tag}@{commit}, {len(data['packages'])} package(s))")

if validated == 0:
    raise SystemExit(f"No manifest matched component '{target}'")
PY

if [[ "${VALIDATE_ONLY}" == "1" ]]; then
  echo "Validated backend packaging manifests successfully."
  exit 0
fi

if [[ -n "${VERIFY_DEBS_DIR}" ]]; then
  if ! command -v dpkg-deb >/dev/null 2>&1; then
    echo "dpkg-deb is required to verify .deb packages." >&2
    exit 1
  fi
  python3 - "${VERIFY_DEBS_DIR}" <<'PY'
import subprocess
import sys
from pathlib import Path

deb_dir = Path(sys.argv[1])
debs = sorted(deb_dir.glob("*.deb"))
if not debs:
    raise SystemExit(f"No .deb packages found in {deb_dir}")

for deb in debs:
    info = subprocess.run(["dpkg-deb", "--info", str(deb)], capture_output=True, text=True, check=True).stdout
    contents = subprocess.run(["dpkg-deb", "--contents", str(deb)], capture_output=True, text=True, check=True).stdout
    pkg_name = ""
    for line in info.splitlines():
        if line.strip().startswith("Package:"):
            pkg_name = line.split(":", 1)[1].strip()
            break
    if not pkg_name:
        raise SystemExit(f"{deb.name}: missing Package field")
    if f"/usr/share/doc/{pkg_name}/copyright" not in contents:
        raise SystemExit(f"{deb.name}: missing /usr/share/doc/{pkg_name}/copyright")
    if f"/usr/share/doc/{pkg_name}/spdx.json" not in contents:
        raise SystemExit(f"{deb.name}: missing /usr/share/doc/{pkg_name}/spdx.json")
    if "/etc/ld.so.conf.d/" in contents:
        raise SystemExit(f"{deb.name}: forbidden /etc/ld.so.conf.d/ runtime override")
    if pkg_name.startswith("smoothllm-aimee"):
        for req_doc in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            if f"/usr/share/doc/{pkg_name}/{req_doc}" not in contents:
                raise SystemExit(f"{deb.name}: AGPL-3.0-only package missing {req_doc}")
    if pkg_name == "smoothllm-aimee-native" and "/usr/share/smoothllm/aimee-native/SUPPORTED_MODELS.json" not in contents:
        raise SystemExit(f"{deb.name}: missing SUPPORTED_MODELS.json manifest")
    if pkg_name.startswith("smoothllm-backend-radiance") and f"/usr/share/doc/{pkg_name}/NOTICE" not in contents:
        raise SystemExit(f"{deb.name}: Apache-2.0 Radiance package missing NOTICE")
    if pkg_name.startswith("smoothllm-backend-smoothinfer") and f"/usr/share/doc/{pkg_name}/NOTICE" not in contents:
        raise SystemExit(f"{deb.name}: Apache-2.0 Smoothinfer package missing NOTICE")
    has_payload = False
    for line in contents.splitlines():
        if not line or line.startswith("d"):
            continue
        parts = line.split()
        if len(parts) < 6:
            continue
        entry = "/" + parts[5].lstrip("./")
        if (
            not entry.startswith(f"/usr/share/doc/{pkg_name}/")
            and not entry.startswith("/usr/share/smoothllm/manifests/")
            and entry != "/usr/share/smoothllm/aimee-native/SUPPORTED_MODELS.json"
        ):
            has_payload = True
            break
    if not has_payload:
        raise SystemExit(f"{deb.name}: contains only metadata/docs and no native payload files")
    print(f"VERIFIED: {deb.name} ({pkg_name})")
PY
  exit 0
fi

if [[ -z "${PAYLOAD_DIR}" ]]; then
  echo "--payload-dir is required: refusing to assemble packages without native build outputs." >&2
  exit 2
fi

python3 - "${BACKENDS_DIR}" "${TARGET_COMPONENT}" "${OUT_DIR}" "${VERSION}" "${PAYLOAD_DIR}" "${ONLY_STAGED}" <<'PY'
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

backends_dir = Path(sys.argv[1])
target = sys.argv[2].strip()
out_dir = Path(sys.argv[3])
version = sys.argv[4]
payload_dir = Path(sys.argv[5]).resolve()
only_staged = sys.argv[6] == "1"
OPTIONAL_SPLIT_ROLES = {"gpu-plugin", "kernel-plugin", "geometry-backend", "runtime-target"}


def validate_payload(payload: Path, data: dict, pkg: dict) -> None:
    name = pkg["name"]
    if not payload.is_dir() or payload.is_symlink() or (payload / "DEBIAN").exists():
        raise SystemExit(f"{name}: expected a staged filesystem tree (no DEBIAN directory)")

    def contains_elf(path: Path) -> bool:
        if not path.is_file() or not path.resolve().is_relative_to(payload):
            return False
        with path.open("rb") as stream:
            return stream.read(4) == b"\x7fELF"

    for binary in pkg.get("binaries", []):
        binary_path = payload / binary.lstrip("/")
        if not contains_elf(binary_path) or not os.access(binary_path, os.X_OK):
            raise SystemExit(f"{name}: missing native executable {binary}")

    for plugin in pkg.get("plugins", []):
        prefix = payload / data["install_prefix"].lstrip("/")
        if not any(contains_elf(p) for p in prefix.glob(plugin)):
            raise SystemExit(f"{name}: missing native plugin {plugin}")

    if pkg.get("role") == "isolated-runtime":
        prefix = payload / pkg["install_prefix"].lstrip("/")
        for required in ("bin/rocminfo", "lib/libamdhip64.so", "lib/libhsa-runtime64.so"):
            if not contains_elf(prefix / required):
                raise SystemExit(f"{name}: missing isolated runtime file {required}")
        unexpected = next(
            (
                p
                for p in payload.rglob("*")
                if not p.is_dir()
                and not p.is_relative_to(prefix)
                and not p.is_relative_to(payload / "usr/share/doc" / name)
            ),
            None,
        )
        if unexpected:
            raise SystemExit(
                f"{name}: unexpected file outside isolated prefix: {unexpected.relative_to(payload)}"
            )

    if pkg.get("role") == "runtime-target":
        prefix = payload / pkg["install_prefix"].lstrip("/")
        has_target_artifact = prefix.is_dir() and any(
            p.is_file()
            and (
                contains_elf(p)
                or p.suffix in {".co", ".hsaco", ".dat", ".bc", ".a"}
                or ".so" in p.name
            )
            for p in prefix.rglob("*")
        )
        if not has_target_artifact:
            raise SystemExit(f"{name}: missing native target artifacts under {pkg['install_prefix']}")
        unexpected = next(
            (
                p
                for p in payload.rglob("*")
                if not p.is_dir()
                and not p.is_relative_to(prefix)
                and not p.is_relative_to(payload / "usr/share/doc" / name)
            ),
            None,
        )
        if unexpected:
            raise SystemExit(
                f"{name}: unexpected file outside isolated prefix: {unexpected.relative_to(payload)}"
            )

    doc_dir = payload / "usr/share/doc" / name
    for license_path in data.get("license_files", []):
        if not (doc_dir / license_path).exists():
            raise SystemExit(f"{name}: missing upstream license material {license_path}")

    if (payload / "etc/ld.so.conf.d").exists():
        raise SystemExit(f"{name}: forbidden /etc/ld.so.conf.d/ runtime override")


selected = []
for path in sorted(backends_dir.glob("*.json")):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not target or data["component"] == target:
        pkgs_to_build = []
        for pkg in data["packages"]:
            pkg_payload = payload_dir / pkg["name"]
            if only_staged and pkg.get("role") in OPTIONAL_SPLIT_ROLES and not pkg_payload.exists():
                continue
            validate_payload(pkg_payload, data, pkg)
            pkgs_to_build.append(pkg)
        selected.append((path, data, pkgs_to_build))

if not shutil.which("dpkg-deb"):
    raise SystemExit("dpkg-deb is required to assemble .deb packages")

out_dir.mkdir(parents=True, exist_ok=True)
print(f"Assembling reproducible backend/Aimee .deb packages into {out_dir} for version {version}...")

for path, data, pkgs_to_build in selected:
    comp = data["component"]
    tag = data.get("upstream_tag") or data.get("pinned_tag")
    commit = data.get("upstream_commit") or data.get("pinned_commit")
    arch = data["architecture"]
    for pkg in pkgs_to_build:
        name = pkg["name"]
        pkg_lic = pkg.get("license", data["license"])
        desc = pkg.get("description") or f"SmoothLLM {comp} package ({name})"
        depends = ", ".join(
            dep.replace("${binary:Version}", version) for dep in (pkg.get("depends") or [])
        )
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "package"
            shutil.copytree(payload_dir / name, stage, symlinks=True)
            (stage / "DEBIAN").mkdir()
            doc_dir = stage / "usr/share/doc" / name
            doc_dir.mkdir(parents=True, exist_ok=True)
            manifest_dir = stage / "usr/share/smoothllm/manifests"
            manifest_dir.mkdir(parents=True, exist_ok=True)

            control_lines = [
                f"Package: {name}",
                f"Version: {version}",
                f"Architecture: {arch}",
                "Maintainer: RakuenSoftware <maintainers@rakuensoftware.com>",
                "Section: admin",
                "Priority: optional",
            ]
            if depends:
                control_lines.append(f"Depends: {depends}")
            control_lines.extend([
                f"Homepage: {data['upstream_repo']}",
                f"Description: {desc}",
                f" Pinned upstream tag {tag} ({commit}).",
                f" License: {pkg_lic}.",
            ])
            (stage / "DEBIAN/control").write_text("\n".join(control_lines) + "\n", encoding="utf-8")

            src_url = data.get("corresponding_source_url", data["upstream_repo"])
            copyright_text = (
                f"Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
                f"Upstream-Name: {comp}\n"
                f"Source: {src_url}\n\n"
                f"Files: *\n"
                f"License: {pkg_lic}\n"
            )
            (doc_dir / "copyright").write_text(copyright_text, encoding="utf-8")

            notice = doc_dir / "NOTICE"
            if not notice.exists():
                notice.write_text(
                    f"SmoothLLM package: {name}\n"
                    f"Upstream component: {comp} ({tag} @ {commit})\n"
                    f"License: {pkg_lic}\n"
                    f"Corresponding source: {src_url}\n",
                    encoding="utf-8",
                )

            if name == "smoothllm-aimee-native":
                an_share = stage / "usr/share/smoothllm/aimee-native"
                an_share.mkdir(parents=True, exist_ok=True)
                manifest_target = an_share / "SUPPORTED_MODELS.json"
                if not manifest_target.exists():
                    manifest_target.write_text(
                        json.dumps(
                            {
                                "upstream_tag": tag,
                                "upstream_commit": commit,
                                "supported_engines": data.get("supported_engines", []),
                                "supported_models": data.get("supported_models", []),
                            },
                            indent=2,
                        )
                        + "\n",
                        encoding="utf-8",
                    )

            (doc_dir / "spdx.json").write_text(
                json.dumps(
                    {
                        "spdxVersion": "SPDX-2.3",
                        "name": name,
                        "version": version,
                        "licenseConcluded": pkg_lic,
                        "upstreamRepo": data["upstream_repo"],
                        "upstreamTag": tag,
                        "upstreamCommit": commit,
                        "correspondingSourceUrl": src_url,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            shutil.copy2(path, manifest_dir / f"{name}.json")
            # Re-establish hardlinks among identical Go multicall module binaries after copytree
            mod_dir = stage / "usr/libexec/aimee-modules"
            if mod_dir.is_dir():
                seen_hashes: dict[bytes, Path] = {}
                import hashlib
                for mf in sorted(mod_dir.glob("aimee-module-*")):
                    if not mf.is_file() or mf.is_symlink():
                        continue
                    digest = hashlib.sha256(mf.read_bytes()).digest()
                    if digest in seen_hashes:
                        mf.unlink()
                        os.link(seen_hashes[digest], mf)
                    else:
                        seen_hashes[digest] = mf
            out_deb = out_dir / f"{name}_{version}_{arch}.deb"
            subprocess.run(
                ["dpkg-deb", "--root-owner-group", "--build", str(stage), str(out_deb)],
                check=True,
            )
PY
