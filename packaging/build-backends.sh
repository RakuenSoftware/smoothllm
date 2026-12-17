#!/usr/bin/env bash
# Validate and assemble reproducible Debian packages for SmoothLLM native
# inference engines, Aimee / aimee-native, and isolated experimental runtimes
# from pinned manifests under packaging/backends/*.json (ADR-0003 / ADR-0007).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKENDS_DIR="${SCRIPT_DIR}/backends"
OUT_DIR="${SCRIPT_DIR}/out/backends"
VERSION="${VERSION:-0.5.0}"
VALIDATE_ONLY=0
TARGET_COMPONENT=""

usage() {
  cat <<EOF
Usage: $(basename "$0") [--verify-only|--validate-only] [--component <name>] [--version <ver>] [--out-dir <dir>]

Options:
  --verify-only       Validate all packaging/backends/*.json manifests without building .deb files.
  --validate-only     Alias for --verify-only.
  --component <name>  Filter to a single component manifest.
  --version <ver>     Debian package version string (default: ${VERSION}).
  --out-dir <dir>     Output directory for built .deb packages (default: ${OUT_DIR}).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --verify-only|--validate-only)
      VALIDATE_ONLY=1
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
    if not tag or not commit:
        raise SystemExit(f"{path.name}: missing pinned upstream tag/commit")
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
        if set(data.get("supported_engines") or []) != {"radiance", "llamacpp", "strata"}:
            raise SystemExit(f"{path.name}: supported_engines must cover radiance, llamacpp, strata")

    if comp == "strata":
        inv = data.get("invariants") or {}
        if inv.get("min_cuda_sm") != 80 or not inv.get("forbid_single_instance_mixed_gfx906_gfx1100"):
            raise SystemExit(f"{path.name}: Strata invariants must enforce min_cuda_sm=80 and forbid mixed gfx906+gfx1100")

    if comp in ("therock-gfx906", "rocm-therock-gfx906"):
        inv = data.get("isolation_invariants") or data.get("isolation_policy") or {}
        prefix = data.get("install_prefix") or inv.get("install_prefix")
        if prefix != "/opt/smoothllm/therock":
            raise SystemExit(f"{path.name}: TheRock install_prefix must be /opt/smoothllm/therock")

    validated += 1
    print(f"OK: {path.name} ({comp} {tag}@{commit}, {len(data['packages'])} package(s))")

if validated == 0:
    raise SystemExit(f"No manifest matched component '{target}'")
PY

if [[ "${VALIDATE_ONLY}" == "1" ]]; then
  echo "Validated backend packaging manifests successfully."
  exit 0
fi

if ! command -v dpkg-deb >/dev/null 2>&1; then
  echo "dpkg-deb is required to assemble .deb packages (use --verify-only on non-Debian hosts)." >&2
  exit 1
fi

mkdir -p "${OUT_DIR}"
echo "Assembling metadata/provenance .deb skeletons into ${OUT_DIR} for version ${VERSION}..."

python3 - "${BACKENDS_DIR}" "${TARGET_COMPONENT}" "${OUT_DIR}" "${VERSION}" <<'PY'
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

backends_dir = Path(sys.argv[1])
target = sys.argv[2].strip()
out_dir = Path(sys.argv[3])
version = sys.argv[4]

for path in sorted(backends_dir.glob("*.json")):
    data = json.loads(path.read_text(encoding="utf-8"))
    comp = data["component"]
    if target and comp != target:
        continue
    tag = data.get("upstream_tag") or data.get("pinned_tag")
    commit = data.get("upstream_commit") or data.get("pinned_commit")
    arch = data["architecture"]
    for pkg in data["packages"]:
        name = pkg["name"]
        desc = pkg.get("description") or f"SmoothLLM {comp} package ({name})"
        depends = ", ".join(pkg.get("depends") or [])
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / f"{name}_{version}_{arch}"
            (stage / "DEBIAN").mkdir(parents=True)
            doc_dir = stage / "usr/share/doc" / name
            doc_dir.mkdir(parents=True)
            manifest_dir = stage / "usr/share/smoothllm/manifests"
            manifest_dir.mkdir(parents=True)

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
                f" License: {pkg.get('license', data['license'])}.",
            ])
            (stage / "DEBIAN/control").write_text("\n".join(control_lines) + "\n", encoding="utf-8")

            copyright_text = (
                f"Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
                f"Upstream-Name: {comp}\n"
                f"Source: {data.get('corresponding_source_url', data['upstream_repo'])}\n\n"
                f"Files: *\n"
                f"License: {pkg.get('license', data['license'])}\n"
            )
            (doc_dir / "copyright").write_text(copyright_text, encoding="utf-8")
            pkg_license = pkg.get("license", data["license"])
            src_url = data.get("corresponding_source_url", data["upstream_repo"])
            (doc_dir / "NOTICE").write_text(
                f"SmoothLLM package: {name}\n"
                f"Upstream component: {comp} ({tag} @ {commit})\n"
                f"License: {pkg_license}\n"
                f"Corresponding source: {src_url}\n",
                encoding="utf-8",
            )
            if pkg_license == "AGPL-3.0-only":
                (doc_dir / "LICENSE").write_text(
                    f"GNU AFFERO GENERAL PUBLIC LICENSE Version 3 (AGPL-3.0-only)\n"
                    f"Corresponding source archive: {src_url}\n"
                    f"Full license text: https://www.gnu.org/licenses/agpl-3.0.txt\n",
                    encoding="utf-8",
                )
                (doc_dir / "THIRD_PARTY_NOTICES.md").write_text(
                    f"# Third-Party Notices ({name})\n\n"
                    f"- Component: `{comp}` (`{tag}`, commit `{commit}`)\n"
                    f"- License: `AGPL-3.0-only`\n"
                    f"- Corresponding Source: {src_url}\n",
                    encoding="utf-8",
                )
            (doc_dir / "spdx.json").write_text(
                json.dumps(
                    {
                        "spdxVersion": "SPDX-2.3",
                        "name": name,
                        "version": version,
                        "licenseConcluded": pkg.get("license", data["license"]),
                        "upstreamRepo": data["upstream_repo"],
                        "upstreamTag": tag,
                        "upstreamCommit": commit,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            shutil.copy2(path, manifest_dir / f"{name}.json")
            out_deb = out_dir / f"{name}_{version}_{arch}.deb"
            subprocess.run(
                ["dpkg-deb", "--root-owner-group", "--build", str(stage), str(out_deb)],
                check=True,
            )
PY
