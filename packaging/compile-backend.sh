#!/usr/bin/env bash
# Reproducible native compiler & Debian payload stager for SmoothLLM P0 engines,
# Aimee / aimee-native, and isolated experimental TheRock runtimes (ADR-0003 / ADR-0007).
#
# Reads pinned commit SHAs, flags, and package layouts from packaging/backends/<component>.json,
# builds upstream sources cleanly into per-package --payload-dir trees, and delegates final
# .deb assembly + verification to packaging/build-backends.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKENDS_DIR="${SCRIPT_DIR}/backends"
WORK_DIR="${WORK_DIR:-/tmp/smoothllm-backend-build}"
OUT_DIR="${SCRIPT_DIR}/out/backends"
VERSION="${VERSION:-0.5.0}"
COMPONENT=""
PLAN_ONLY=0
JOBS="${JOBS:-$(nproc 2>/dev/null || echo 4)}"
GPU_BACKENDS="${GPU_BACKENDS:-cpu,vulkan}"
THEROCK_TARGETS="${THEROCK_TARGETS:-}"
THEROCK_ROOT="${THEROCK_ROOT:-/opt/smoothllm/therock}"

usage() {
  cat <<EOF
Usage: $(basename "$0") --component <name> [--plan-only] [--version <ver>] [--work-dir <dir>] [--out-dir <dir>] [--jobs <n>] [--gpu-backends <csv>] [--therock-targets <csv>]

Components:
  llamacpp | radiance | smoothinfer | aimee | aimee-native | therock

Options:
  --component <name>       Required component matching packaging/backends/<name>.json.
  --plan-only              Emit deterministic JSON build plan from pinned manifest without cloning or compiling.
  --version <ver>          Debian package version string (default: ${VERSION}).
  --work-dir <dir>         Build scratch directory (default: ${WORK_DIR}).
  --out-dir <dir>          Output directory for built .deb packages (default: ${OUT_DIR}).
  --jobs <n>               Parallel compiler jobs (default: ${JOBS}).
  --gpu-backends <csv>     Optional comma-separated GPU backends for llamacpp (default: ${GPU_BACKENDS}).
  --therock-targets <csv>  Optional comma-separated AMDGPU targets for therock (default: manifest default_amdgpu_targets).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --component)
      COMPONENT="$2"
      shift 2
      ;;
    --plan-only)
      PLAN_ONLY=1
      shift
      ;;
    --version)
      VERSION="$2"
      shift 2
      ;;
    --work-dir)
      WORK_DIR="$2"
      shift 2
      ;;
    --out-dir)
      OUT_DIR="$2"
      shift 2
      ;;
    --jobs)
      JOBS="$2"
      shift 2
      ;;
    --gpu-backends)
      GPU_BACKENDS="$2"
      shift 2
      ;;
    --therock-targets)
      THEROCK_TARGETS="$2"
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

if [[ -z "${COMPONENT}" ]]; then
  echo "error: --component is required" >&2
  usage >&2
  exit 2
fi

MANIFEST="${BACKENDS_DIR}/${COMPONENT}.json"
if [[ ! -f "${MANIFEST}" ]]; then
  echo "error: manifest not found: ${MANIFEST}" >&2
  exit 2
fi

# Always validate manifest invariants before planning or compiling
"${SCRIPT_DIR}/build-backends.sh" --validate-only --component "${COMPONENT}" >/dev/null

PLAN_JSON="$(python3 - "${MANIFEST}" "${VERSION}" "${WORK_DIR}" "${OUT_DIR}" "${GPU_BACKENDS}" "${THEROCK_TARGETS}" <<'PY'
import json
import sys
from pathlib import Path

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
version, work_dir, out_dir, gpu_backends, therock_targets_arg = sys.argv[2:7]
default_targets = manifest.get("default_amdgpu_targets") or manifest.get("amdgpu_targets") or []
selected_targets = (
    [x.strip() for x in therock_targets_arg.split(",") if x.strip()]
    if therock_targets_arg.strip()
    else list(default_targets)
)
plan = {
    "component": manifest["component"],
    "upstream_repo": manifest["upstream_repo"],
    "upstream_tag": manifest.get("upstream_tag") or manifest.get("pinned_tag"),
    "upstream_commit": manifest.get("upstream_commit") or manifest.get("pinned_commit"),
    "license": manifest["license"],
    "architecture": manifest["architecture"],
    "build_system": manifest.get("build_system", "cmake"),
    "version": version,
    "work_dir": work_dir,
    "out_dir": out_dir,
    "gpu_backends": [x.strip() for x in gpu_backends.split(",") if x.strip()],
    "therock_targets": selected_targets,
    "packages": [p["name"] for p in manifest["packages"]],
    "license_files": manifest.get("license_files", []),
    "cmake_flags": manifest.get("cmake_flags", []),
    "cargo_manifest_path": manifest.get("cargo_manifest_path"),
    "toolchain": manifest.get("toolchain", {}),
    "install_prefix": manifest.get("install_prefix"),
}
print(json.dumps(plan, indent=2))
PY
)"

if [[ "${PLAN_ONLY}" == "1" ]]; then
  printf '%s\n' "${PLAN_JSON}"
  exit 0
fi

UPSTREAM_REPO="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["upstream_repo"])' "${PLAN_JSON}")"
UPSTREAM_COMMIT="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["upstream_commit"])' "${PLAN_JSON}")"
SRC_DIR="${WORK_DIR}/src/${COMPONENT}"
BUILD_DIR="${WORK_DIR}/build/${COMPONENT}"
PAYLOAD_DIR="${WORK_DIR}/payload/${COMPONENT}"

rm -rf "${BUILD_DIR}" "${PAYLOAD_DIR}"
mkdir -p "${WORK_DIR}/src" "${BUILD_DIR}" "${PAYLOAD_DIR}"

if [[ ! -d "${SRC_DIR}/.git" ]]; then
  git clone --no-checkout "${UPSTREAM_REPO}" "${SRC_DIR}"
fi
git -C "${SRC_DIR}" fetch --depth 1 origin "${UPSTREAM_COMMIT}" || git -C "${SRC_DIR}" fetch origin
git -C "${SRC_DIR}" checkout --force "${UPSTREAM_COMMIT}"
ACTUAL_SHA="$(git -C "${SRC_DIR}" rev-parse HEAD)"
if [[ "${ACTUAL_SHA}" != "${UPSTREAM_COMMIT}" ]]; then
  echo "error: pinned commit mismatch for ${COMPONENT}: expected ${UPSTREAM_COMMIT}, got ${ACTUAL_SHA}" >&2
  exit 1
fi

stage_licenses() {
  local pkg_name="$1"
  local doc_dir="${PAYLOAD_DIR}/${pkg_name}/usr/share/doc/${pkg_name}"
  mkdir -p "${doc_dir}"
  for lic in LICENSE NOTICE THIRD_PARTY_NOTICES.md; do
    if [[ -f "${SRC_DIR}/${lic}" ]]; then
      cp -a "${SRC_DIR}/${lic}" "${doc_dir}/${lic}"
    fi
  done
  if [[ ! -f "${doc_dir}/THIRD_PARTY_NOTICES.md" && -f "${SRC_DIR}/NOTICE" ]]; then
    cp -a "${SRC_DIR}/NOTICE" "${doc_dir}/THIRD_PARTY_NOTICES.md"
  fi
  if [[ -d "${SRC_DIR}/notices" ]]; then
    cp -a "${SRC_DIR}/notices" "${doc_dir}/notices"
  fi
  if [[ ! -f "${doc_dir}/NOTICE" ]]; then
    cat > "${doc_dir}/NOTICE" <<EOF
SmoothLLM package: ${pkg_name}
Upstream component: ${COMPONENT} (${UPSTREAM_COMMIT})
Upstream repository: ${UPSTREAM_REPO}
EOF
  fi
}

case "${COMPONENT}" in
  llamacpp)
    CMAKE_ARGS=(
      -S "${SRC_DIR}"
      -B "${BUILD_DIR}"
      -DCMAKE_BUILD_TYPE=Release
      -DGGML_BACKEND_DL=ON
      -DGGML_CPU_ALL_VARIANTS=ON
      -DGGML_NATIVE=OFF
      -DLLAMA_BUILD_SERVER=ON
      -DLLAMA_BUILD_TESTS=OFF
    )
    [[ ",${GPU_BACKENDS}," == *",vulkan,"* ]] && CMAKE_ARGS+=(-DGGML_VULKAN=ON)
    if [[ ",${GPU_BACKENDS}," == *",hip,"* ]]; then
      HIP_TARGETS="${LLAMACPP_HIP_TARGETS:-gfx1100;gfx906;gfx1201;gfx1151;gfx1030;gfx908}"
      CMAKE_ARGS+=(
        -DGGML_HIP=ON
        -DAMDGPU_TARGETS="${HIP_TARGETS}"
      )
      if [[ "${LLAMACPP_HIP_GRAPHS:-1}" == "1" ]]; then
        CMAKE_ARGS+=(-DGGML_HIP_GRAPHS=ON)
      fi
      if [[ "${LLAMACPP_HIP_ROCWMMA_FATTN:-1}" == "1" ]]; then
        CMAKE_ARGS+=(-DGGML_HIP_ROCWMMA_FATTN=ON)
      fi
      if [[ -d "${THEROCK_ROOT}" ]]; then
        CMAKE_ARGS+=(-DCMAKE_PREFIX_PATH="${THEROCK_ROOT}" -DROCM_PATH="${THEROCK_ROOT}")
      fi
    fi
    if [[ ",${GPU_BACKENDS}," == *",cuda,"* ]]; then
      CMAKE_ARGS+=(-DGGML_CUDA=ON)
      if [[ "${LLAMACPP_CUDA_GRAPHS:-1}" == "1" ]]; then
        CMAKE_ARGS+=(-DGGML_CUDA_GRAPHS=ON)
      fi
      if [[ "${LLAMACPP_CUDA_FA_ALL_QUANTS:-1}" == "1" ]]; then
        CMAKE_ARGS+=(-DGGML_CUDA_FA_ALL_QUANTS=ON)
      fi
    fi
    [[ ",${GPU_BACKENDS}," == *",sycl,"* ]] && CMAKE_ARGS+=(-DGGML_SYCL=ON)

    cmake "${CMAKE_ARGS[@]}"
    cmake --build "${BUILD_DIR}" -j "${JOBS}" --target llama-server llama-bench llama-cli

    base_pkg="smoothllm-backend-llamacpp"
    mkdir -p "${PAYLOAD_DIR}/${base_pkg}/usr/bin" "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/llamacpp"
    install -m 0755 "${BUILD_DIR}/bin/llama-server" "${PAYLOAD_DIR}/${base_pkg}/usr/bin/llama-server"
    install -m 0755 "${BUILD_DIR}/bin/llama-bench" "${PAYLOAD_DIR}/${base_pkg}/usr/bin/llama-bench"
    install -m 0755 "${BUILD_DIR}/bin/llama-cli" "${PAYLOAD_DIR}/${base_pkg}/usr/bin/llama-cli"
    cp -a "${BUILD_DIR}/bin"/libggml-cpu*.so* "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/llamacpp/"
    cp -a "${BUILD_DIR}/bin"/libllama*.so* "${BUILD_DIR}/bin"/libggml*.so* "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/llamacpp/" 2>/dev/null || true
    rm -f "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/llamacpp"/libggml-{vulkan,hip,cuda,sycl}*.so*
    stage_licenses "${base_pkg}"

    for backend in vulkan hip cuda sycl; do
      plug_pkg="smoothllm-backend-llamacpp-${backend}"
      if compgen -G "${BUILD_DIR}/bin/libggml-${backend}*.so*" >/dev/null; then
        mkdir -p "${PAYLOAD_DIR}/${plug_pkg}/usr/lib/smoothllm/llamacpp"
        cp -a "${BUILD_DIR}/bin/libggml-${backend}"*.so* "${PAYLOAD_DIR}/${plug_pkg}/usr/lib/smoothllm/llamacpp/"
        stage_licenses "${plug_pkg}"
      fi
    done
    ;;

  aimee-native)
    manifest_path="${SRC_DIR}/distribution/launcher/Cargo.toml"
    CARGO_PROFILE_RELEASE_PANIC=abort cargo build --release --locked --manifest-path "${manifest_path}" --target-dir "${BUILD_DIR}"
    pkg="smoothllm-aimee-native"
    mkdir -p "${PAYLOAD_DIR}/${pkg}/usr/bin"
    install -m 0755 "${BUILD_DIR}/release/aimee-native" "${PAYLOAD_DIR}/${pkg}/usr/bin/aimee-native"
    # Note: smoothllm-aimee-native@.service is owned by smoothllm-tools to avoid dpkg file overlap.
    stage_licenses "${pkg}"
    ;;

  aimee)
    UPSTREAM_TAG="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["upstream_tag"])' "${PLAN_JSON}")"
    AIMEE_VER="${UPSTREAM_TAG#v}"
    [[ -n "${AIMEE_VER}" ]] || AIMEE_VER="$(cat "${SRC_DIR}/src/core/VERSION" 2>/dev/null || echo "${VERSION}")"
    AIMEE_MOD_DIR="${BUILD_DIR}/go-bins"
    AIMEE_MEM_DIR="${BUILD_DIR}/memory-bundle"
    AIMEE_THIN_DIR="${BUILD_DIR}/thinclient-build"
    AIMEE_MODRT_DIR="${BUILD_DIR}/module-runtime"
    mkdir -p "${AIMEE_MOD_DIR}" "${AIMEE_MEM_DIR}" "${AIMEE_THIN_DIR}"
    rm -rf "${AIMEE_MODRT_DIR}"

    # 1. Build stripped Go control-plane, module runtime, and delegate egress binaries
    (
      cd "${SRC_DIR}/server-go"
      GO_BUILD_FLAGS=(-trimpath -buildvcs=false -ldflags="-s -w")
      CGO_ENABLED=0 go build "${GO_BUILD_FLAGS[@]}" -o "${AIMEE_MOD_DIR}/aimee-module" ./cmd/aimee-module
      CGO_ENABLED=0 go build "${GO_BUILD_FLAGS[@]}" -o "${AIMEE_MOD_DIR}/aimee-module-config" github.com/RakuenSoftware/aimee-module-config/runtime
      CGO_ENABLED=0 go build "${GO_BUILD_FLAGS[@]}" -o "${AIMEE_MOD_DIR}/aimee-wfe" ./cmd/aimee-server
      CGO_ENABLED=0 go build "${GO_BUILD_FLAGS[@]}" -o "${AIMEE_MOD_DIR}/aimee-delegate-egress" ./modules/delegates/cmd/aimee-delegate-egress
    )

    # 2. Build LTO -O2 C CLI, server, forwarder, and Release thin-client shared library
    AIMEE_MEM_IMG_DIR="${BUILD_DIR}/aims-memory-image"
    rm -rf "${AIMEE_MEM_IMG_DIR}"
    (
      cd "${SRC_DIR}"
      mkdir -p src/vendor
      sh scripts/fetch-treesitter.sh
      if [[ -f scripts/provide_ouroboros_ring.py ]]; then
        OURO_RING_CFLAGS='-fPIC' python3 -I scripts/provide_ouroboros_ring.py src/build/deps/ouroboros-ring
      fi
      memory_make=""
      if [[ -f scripts/check_memory_bundle.py ]]; then
        python3 -I scripts/check_memory_bundle.py --platform linux-amd64 --unpack "${AIMEE_MEM_DIR}"
        memory_make="-f Makefile -f ${AIMEE_MEM_DIR}/link/overlay-link.mk AIMS_VENDOR=${AIMEE_MEM_DIR}"
        # Assemble runtime memory bundle layout matching upstream Dockerfile.server
        # (includes contract files required by prepare.py; excludes build-only .a archives).
        install -d "${AIMEE_MEM_IMG_DIR}/source/src/modules" "${AIMEE_MEM_IMG_DIR}/source/tests/baselines/modules"
        cp -a "${AIMEE_MEM_DIR}/bin" "${AIMEE_MEM_DIR}/provision" "${AIMEE_MEM_IMG_DIR}/"
        cp -a "${AIMEE_MEM_DIR}/MANIFEST.json" "${AIMEE_MEM_IMG_DIR}/MANIFEST.json"
        cp -a "src/modules/process-contracts.json" "${AIMEE_MEM_IMG_DIR}/source/src/modules/"
        cp -a "tests/baselines/modules/canonical-inventory.yaml" "${AIMEE_MEM_IMG_DIR}/source/tests/baselines/modules/"
      fi
      # Preserve upstream -Os -flto (matching Dockerfile.server) so GCC LTO never inlines
      # prepare.py's required SOURCE_CUSTODY_SYMBOLS out of aimee-embedded.
      # shellcheck disable=SC2086
      make -C src ${memory_make} ../aimee-embedded ../aimee ../aimee-forwarder -j"${JOBS}" \
        AIMEE_TREESITTER=1 GIT_VERSION="v${AIMEE_VER}"
      # Build-time gate: verify every custody and recall-activation symbol required by aims-memory prepare.py.
      if [[ -x "${SRC_DIR}/aimee-embedded" && -d "${AIMEE_MEM_IMG_DIR}" ]]; then
        python3 - "${SRC_DIR}/aimee-embedded" <<'PYEOF'
import subprocess, sys
bin_path = sys.argv[1]
syms = {
    parts[-1]
    for line in subprocess.check_output(["nm", bin_path], text=True).splitlines()
    if len(parts := line.split()) >= 2
}
required = {
    "aimee_source_custody_contract_v1",
    "aimee_source_completion_contract_v1",
    "server_native_history_tool_sources_preserved",
    "server_native_history_accept_message_tool_sources",
    "server_native_history_verify_message_tool_sources",
    "aimee_ir_session_emit_tool_result_with_source",
    "db1_session_tool_source_append",
    "db1_session_tool_source_history_save",
    "aimee_tool_source_visible_valid",
    "agent_tool_source_scope_begin",
    "agent_tool_source_scope_finish",
    "aimee_module_tool_source_verify",
    "aimee_module_history_tool_source_accept",
    "aimee_module_tool_source_mode",
    "aimee_module_commands_dispatch_declared_raw_context_timeout",
    "aims_recall_activation_v1",
    "aimee_memory_opaque_fields_contract_v1",
}
missing = sorted(required - syms)
if missing:
    raise SystemExit(f"aimee-embedded missing prepare.py contract symbols: {missing}")
print(f"OK: verified all {len(required)} aims-memory custody/recall symbols in {bin_path}")
PYEOF
      fi
      cmake -S . -B "${AIMEE_THIN_DIR}" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr
      cmake --build "${AIMEE_THIN_DIR}" --target aimee-client -j"${JOBS}"
      python3 scripts/export_c_repositories.py --runtime-bundle "${AIMEE_MODRT_DIR}"
    )

    # 3. Build embedded-capable React SPA (vendored @rakuensoftware/smoothgui, singlefile output)
    (
      cd "${SRC_DIR}/frontend"
      npm ci --no-audit --no-fund
      npm run build
    )

    # 4. Build aimee-runtime-web (Go + cgo linked against libaimee-client.so)
    AIMEE_PC_DIR="${BUILD_DIR}/pkgconfig"
    mkdir -p "${AIMEE_PC_DIR}/include/aimee-client" "${AIMEE_PC_DIR}/lib"
    cp -a "${AIMEE_THIN_DIR}/libaimee-client.so" "${AIMEE_PC_DIR}/lib/libaimee-client.so"
    cp -a "${SRC_DIR}/src/headers/cli_client.h" "${AIMEE_PC_DIR}/include/aimee-client/cli_client.h"
    sed \
      -e "s|^prefix=.*|prefix=${AIMEE_PC_DIR}|" \
      -e "s|^libdir=.*|libdir=\${prefix}/lib|" \
      -e "s|^includedir=.*|includedir=\${prefix}/include|" \
      "${AIMEE_THIN_DIR}/aimee-client-install.pc" > "${AIMEE_PC_DIR}/aimee-client.pc"
    (
      cd "${SRC_DIR}/runtime-web"
      PKG_CONFIG_PATH="${AIMEE_PC_DIR}" \
      CGO_CFLAGS="-I${AIMEE_PC_DIR}/include/aimee-client" \
      CGO_LDFLAGS="-L${AIMEE_PC_DIR}/lib -laimee-client -Wl,-rpath,/usr/lib/smoothllm/aimee" \
      CGO_ENABLED=1 go build -trimpath -buildvcs=false -ldflags="-s -w" -o "${AIMEE_MOD_DIR}/aimee-runtime-web" .
    )

    # 5. Stage smoothllm-aimee-cli and smoothllm-aimee-server payloads
    for pkg in smoothllm-aimee-cli smoothllm-aimee-server; do
      mkdir -p "${PAYLOAD_DIR}/${pkg}/usr/bin"
      stage_licenses "${pkg}"
    done
    if [[ -f "${SRC_DIR}/install-embedded.sh" ]]; then
      mkdir -p "${AIMEE_MODRT_DIR}/bin"
      install -m 0755 "${AIMEE_MOD_DIR}/aimee-module" "${AIMEE_MODRT_DIR}/bin/.aimee-module-go"
      while IFS= read -r module_id; do
        [[ -n "${module_id}" ]] || continue
        case "${module_id}" in
          roundtable|kb-synthesis|control-web|kb|workflows) continue ;;
        esac
        if [[ "${module_id}" == "config" ]]; then
          install -m 0755 "${AIMEE_MOD_DIR}/aimee-module-config" "${AIMEE_MODRT_DIR}/bin/aimee-module-${module_id}"
        else
          ln "${AIMEE_MODRT_DIR}/bin/.aimee-module-go" "${AIMEE_MODRT_DIR}/bin/aimee-module-${module_id}"
        fi
      done < "${AIMEE_MODRT_DIR}/go.modules"
      rm -f "${AIMEE_MODRT_DIR}/bin/.aimee-module-go"
      # Stage single-binary aimee-embedded (server + thin client with local UDS) into
      # AIMEE_THIN_DIR so install-embedded.sh installs /usr/bin/aimee-embedded and symlinks
      # /usr/bin/aimee-server -> aimee-embedded.
      install -m 0755 "${SRC_DIR}/aimee" "${AIMEE_THIN_DIR}/aimee"
      if [[ -x "${SRC_DIR}/aimee-embedded" ]]; then
        install -m 0755 "${SRC_DIR}/aimee-embedded" "${AIMEE_THIN_DIR}/aimee-embedded"
      elif [[ -x "${SRC_DIR}/aimee-server" ]]; then
        install -m 0755 "${SRC_DIR}/aimee-server" "${AIMEE_THIN_DIR}/aimee-server"
      fi
      mem_bundle_stage="${AIMEE_MEM_IMG_DIR}"
      [[ -d "${mem_bundle_stage}" ]] || mem_bundle_stage="${AIMEE_MEM_DIR}"
      bash "${SRC_DIR}/install-embedded.sh" install \
        --smoothllm \
        --from-source "${SRC_DIR}" \
        --build-dir "${AIMEE_THIN_DIR}" \
        --module-bundle "${AIMEE_MODRT_DIR}" \
        --memory-bundle "${mem_bundle_stage}" \
        --runtime-web-bin "${AIMEE_MOD_DIR}/aimee-runtime-web" \
        --spa "${SRC_DIR}/frontend/dist/index.html" \
        --stage-dir "${PAYLOAD_DIR}/smoothllm-aimee-server" \
        --no-systemd
      # Deduplicate installed Go module binaries via hardlinks inside the .deb payload
      # (install-embedded.sh uses `install` which copies each module independently).
      if [[ -d "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/libexec/aimee-modules" ]]; then
        first_go_mod=""
        for mbin in "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/libexec/aimee-modules"/aimee-module-*; do
          [[ -f "${mbin}" ]] || continue
          [[ "$(basename "${mbin}")" == "aimee-module-config" ]] && continue
          if [[ -z "${first_go_mod}" ]]; then
            first_go_mod="${mbin}"
          elif cmp -s "${first_go_mod}" "${mbin}"; then
            ln -f "${first_go_mod}" "${mbin}"
          fi
        done
      fi
      # Stage SPA under /usr/share/smoothllm/aimee-runtime-web/index.html as well
      mkdir -p "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/share/smoothllm/aimee-runtime-web"
      install -m 0644 "${SRC_DIR}/frontend/dist/index.html" \
        "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/share/smoothllm/aimee-runtime-web/index.html"
      # Keep smoothllm-aimee-cli cleanly separated (standalone zero-DB /usr/bin/aimee + SDK)
      # with zero dpkg file overlap against smoothllm-aimee-server (/usr/bin/aimee-embedded + aimee-server).
      mkdir -p "${PAYLOAD_DIR}/smoothllm-aimee-cli/usr/bin" "${PAYLOAD_DIR}/smoothllm-aimee-cli/usr/lib/smoothllm/aimee"
      rm -f "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/bin/aimee"
      install -m 0755 "${SRC_DIR}/aimee" "${PAYLOAD_DIR}/smoothllm-aimee-cli/usr/bin/aimee"
      for rel_sdk in \
        usr/lib/libaimee-client.so \
        usr/include/aimee-client/cli_client.h \
        usr/lib/pkgconfig/aimee-client.pc \
        usr/lib/systemd/user/aimee-proxy.service; do
        if [[ -f "${PAYLOAD_DIR}/smoothllm-aimee-server/${rel_sdk}" ]]; then
          mkdir -p "${PAYLOAD_DIR}/smoothllm-aimee-cli/$(dirname "${rel_sdk}")"
          mv "${PAYLOAD_DIR}/smoothllm-aimee-server/${rel_sdk}" "${PAYLOAD_DIR}/smoothllm-aimee-cli/${rel_sdk}"
        fi
      done
      install -m 0755 "${AIMEE_THIN_DIR}/libaimee-client.so" \
        "${PAYLOAD_DIR}/smoothllm-aimee-cli/usr/lib/smoothllm/aimee/libaimee-client.so"
    else
      install -m 0755 "${SRC_DIR}/aimee" "${PAYLOAD_DIR}/smoothllm-aimee-cli/usr/bin/aimee"
      mkdir -p "${PAYLOAD_DIR}/smoothllm-aimee-cli/usr/lib/smoothllm/aimee"
      install -m 0755 "${AIMEE_THIN_DIR}/libaimee-client.so" \
        "${PAYLOAD_DIR}/smoothllm-aimee-cli/usr/lib/smoothllm/aimee/libaimee-client.so"

      install -m 0755 "${SRC_DIR}/aimee-server" "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/bin/aimee-server"
      install -m 0755 "${SRC_DIR}/aimee-forwarder" "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/bin/aimee-forwarder"
      install -m 0755 "${AIMEE_MOD_DIR}/aimee-wfe" "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/bin/aimee-wfe"
      install -m 0755 "${AIMEE_MOD_DIR}/aimee-runtime-web" "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/bin/aimee-runtime-web"
      install -m 0755 "${AIMEE_MOD_DIR}/aimee-delegate-egress" "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/bin/aimee-delegate-egress"

      mkdir -p "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/libexec/smoothllm/aimee-modules"
      while IFS= read -r module_id; do
        [[ -n "${module_id}" ]] || continue
        case "${module_id}" in
          roundtable|kb-synthesis|control-web|kb|workflows) continue ;;
        esac
        if [[ "${module_id}" == "config" ]]; then
          mod_bin="${AIMEE_MOD_DIR}/aimee-module-config"
        else
          mod_bin="${AIMEE_MOD_DIR}/aimee-module"
        fi
        install -m 0755 "${mod_bin}" \
          "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/libexec/smoothllm/aimee-modules/aimee-module-${module_id}"
      done < "${AIMEE_MODRT_DIR}/go.modules"

      mkdir -p "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/share/smoothllm/aimee-runtime-web"
      install -m 0644 "${SRC_DIR}/frontend/dist/index.html" \
        "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/share/smoothllm/aimee-runtime-web/index.html"
    fi
    # Bundle patched audit SQLite (>= 3.51.3) in /usr/lib/smoothllm/aimee (unit-scoped, never global ld.so.conf)
    if [[ -f "${SRC_DIR}/scripts/build-audit-sqlite.sh" ]]; then
      mkdir -p "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/lib/smoothllm/aimee"
      sh "${SRC_DIR}/scripts/build-audit-sqlite.sh" "${PAYLOAD_DIR}/smoothllm-aimee-server/usr/lib/smoothllm/aimee"
    fi
    # Note: smoothllm-aimee-server.service is owned by smoothllm-tools to avoid dpkg file overlap.
    ;;

  radiance)
    RADIANCE_CMAKE_ARGS=(
      -S "${SRC_DIR}"
      -B "${BUILD_DIR}"
      -G Ninja
      -DCMAKE_BUILD_TYPE=Release
      -DRAD_BUILD_TESTS=OFF
      -DRAD_HIP_RPATH=ON
      -DCMAKE_INSTALL_PREFIX=/usr/lib/smoothllm/radiance
    )
    if [[ ",${GPU_BACKENDS}," == *",hip,"* ]] && [[ -d "${THEROCK_ROOT}" || -n "$(command -v hipcc || true)" ]]; then
      RAD_TARGETS="${RAD_GPU_TARGETS:-gfx1100;gfx906;gfx1201;gfx1151;gfx1030;gfx908}"
      RADIANCE_CMAKE_ARGS+=(-DRAD_WITH_HIP=ON -DRAD_GPU_TARGETS="${RAD_TARGETS}")
      if [[ -d "${THEROCK_ROOT}" ]]; then
        RADIANCE_CMAKE_ARGS+=(-DCMAKE_PREFIX_PATH="${THEROCK_ROOT}" -DROCM_PATH="${THEROCK_ROOT}")
        export ROCM_PATH="${THEROCK_ROOT}"
      fi
    else
      RADIANCE_CMAKE_ARGS+=(-DRAD_WITH_HIP=OFF)
    fi
    cmake "${RADIANCE_CMAKE_ARGS[@]}"
    cmake --build "${BUILD_DIR}" -j "${JOBS}"
    base_pkg="smoothllm-backend-radiance"
    mkdir -p \
      "${PAYLOAD_DIR}/${base_pkg}/usr/bin" \
      "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/radiance/architectures" \
      "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/radiance/kernels"
    install -m 0755 "${BUILD_DIR}/bin/radiance" "${PAYLOAD_DIR}/${base_pkg}/usr/bin/radiance"
    for tool in rad-convert rad-info rad-yaml rad-kbench rad-tune; do
      if [[ -x "${BUILD_DIR}/bin/${tool}" ]]; then
        install -m 0755 "${BUILD_DIR}/bin/${tool}" "${PAYLOAD_DIR}/${base_pkg}/usr/bin/${tool}"
      fi
    done
    if compgen -G "${BUILD_DIR}/radiance_home/architectures/*.so" >/dev/null; then
      cp -a "${BUILD_DIR}"/radiance_home/architectures/*.so \
        "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/radiance/architectures/"
    fi
    for core_so in libavx.so libgeneric.so libquant.so; do
      if [[ -f "${BUILD_DIR}/radiance_home/kernels/${core_so}" ]]; then
        cp -a "${BUILD_DIR}/radiance_home/kernels/${core_so}" \
          "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/radiance/kernels/"
      fi
    done
    stage_licenses "${base_pkg}"
    for kspec in r3d:libr3d.so r4d:libr4d.so r2d:libr2d.so halo:libhalo.so v20:libv20.so cdna:libcdna.so; do
      slug="${kspec%%:*}"
      soname="${kspec#*:}"
      if [[ -f "${BUILD_DIR}/radiance_home/kernels/${soname}" ]]; then
        kpkg="smoothllm-backend-radiance-${slug}"
        mkdir -p "${PAYLOAD_DIR}/${kpkg}/usr/lib/smoothllm/radiance/kernels"
        cp -a "${BUILD_DIR}/radiance_home/kernels/${soname}" \
          "${PAYLOAD_DIR}/${kpkg}/usr/lib/smoothllm/radiance/kernels/${soname}"
        stage_licenses "${kpkg}"
      fi
    done
    ;;

  smoothinfer)
    SI_CMAKE_ARGS=(
      -S "${SRC_DIR}"
      -B "${BUILD_DIR}"
      -G Ninja
      -DCMAKE_BUILD_TYPE=Release
      -DCMAKE_C_FLAGS_RELEASE="-O3 -DNDEBUG"
      -DCMAKE_CXX_FLAGS_RELEASE="-O3 -DNDEBUG"
      -DSI_BUILD_TESTS=OFF
    )
    if [[ ",${GPU_BACKENDS}," != *",hip,"* ]]; then
      SI_CMAKE_ARGS+=(-DCMAKE_INTERPROCEDURAL_OPTIMIZATION=ON)
    fi
    if [[ ",${GPU_BACKENDS}," == *",vulkan,"* ]]; then
      SI_CMAKE_ARGS+=(-DSI_WITH_VULKAN=ON)
    else
      SI_CMAKE_ARGS+=(-DSI_WITH_VULKAN=OFF)
    fi
    SI_ROCM_DIR=""
    for cand in "${THEROCK_ROOT}" "/opt/rocm/core-10.2" "/opt/rocm"; do
      if [[ -n "${cand}" && -d "${cand}" && -x "${cand}/bin/hipcc" ]]; then
        SI_ROCM_DIR="${cand}"
        break
      fi
    done
    if [[ ",${GPU_BACKENDS}," == *",hip,"* ]] && [[ -n "${SI_ROCM_DIR}" || -n "$(command -v hipcc || true)" ]]; then
      SI_HIP="${SI_HIP_TARGETS:-gfx906;gfx1100;gfx1103;gfx1151;gfx1201}"
      SI_CMAKE_ARGS+=(-DSI_WITH_HIP=ON -DSI_HIP_TARGETS="${SI_HIP}")
      if [[ -n "${SI_ROCM_DIR}" ]]; then
        export ROCM_PATH="${SI_ROCM_DIR}"
        export PATH="${SI_ROCM_DIR}/bin:${SI_ROCM_DIR}/llvm/bin:${PATH}"
        SI_CMAKE_ARGS+=(
          -DCMAKE_PREFIX_PATH="${SI_ROCM_DIR}"
          -DROCM_PATH="${SI_ROCM_DIR}"
          -DCMAKE_SHARED_LINKER_FLAGS="-Wl,--disable-new-dtags -Wl,-rpath,/opt/rocm/core-10.2/lib:/opt/rocm/lib:${THEROCK_ROOT}/lib"
        )
        if [[ -x "${SI_ROCM_DIR}/llvm/bin/clang++" ]]; then
          SI_CMAKE_ARGS+=(-DCMAKE_HIP_COMPILER="${SI_ROCM_DIR}/llvm/bin/clang++")
        fi
      fi
    else
      SI_CMAKE_ARGS+=(-DSI_WITH_HIP=OFF)
    fi
    if [[ ",${GPU_BACKENDS}," == *",cuda,"* ]]; then
      SI_CUDA="${SI_CUDA_ARCHITECTURES:-75;80;86;89;90;120a}"
      SI_CMAKE_ARGS+=(-DSI_WITH_CUDA=ON -DSI_CUDA_ARCHITECTURES="${SI_CUDA}")
    else
      SI_CMAKE_ARGS+=(-DSI_WITH_CUDA=OFF)
    fi
    if [[ ",${GPU_BACKENDS}," == *",xdna,"* ]]; then
      SI_CMAKE_ARGS+=(-DSI_WITH_XDNA=ON)
    else
      SI_CMAKE_ARGS+=(-DSI_WITH_XDNA=OFF)
    fi
    if [[ ",${GPU_BACKENDS}," == *",xpu,"* ]]; then
      SI_CMAKE_ARGS+=(-DSI_WITH_XPU=ON)
    else
      SI_CMAKE_ARGS+=(-DSI_WITH_XPU=OFF)
    fi
    if [[ ",${GPU_BACKENDS}," == *",intel_npu,"* ]]; then
      SI_CMAKE_ARGS+=(-DSI_WITH_INTEL_NPU=ON)
    else
      SI_CMAKE_ARGS+=(-DSI_WITH_INTEL_NPU=OFF)
    fi

    cmake "${SI_CMAKE_ARGS[@]}"
    cmake --build "${BUILD_DIR}" -j "${JOBS}"

    base_pkg="smoothllm-backend-smoothinfer"
    mkdir -p "${PAYLOAD_DIR}/${base_pkg}/usr/bin" "${PAYLOAD_DIR}/${base_pkg}/usr/lib/smoothllm/smoothinfer/backends"
    install -m 0755 "${BUILD_DIR}/smoothinfer" "${PAYLOAD_DIR}/${base_pkg}/usr/bin/smoothinfer"
    stage_licenses "${base_pkg}"

    for bspec in vulkan:libsi_vulkan.so hip:libsi_hip.so cuda:libsi_cuda.so xdna:libsi_xdna.so xpu:libsi_xpu.so intel-npu:libsi_intel_npu.so; do
      slug="${bspec%%:*}"
      soname="${bspec#*:}"
      if [[ -f "${BUILD_DIR}/backends/${soname}" ]]; then
        plug_pkg="smoothllm-backend-smoothinfer-${slug}"
        mkdir -p "${PAYLOAD_DIR}/${plug_pkg}/usr/lib/smoothllm/smoothinfer/backends"
        install -m 0755 "${BUILD_DIR}/backends/${soname}"           "${PAYLOAD_DIR}/${plug_pkg}/usr/lib/smoothllm/smoothinfer/backends/${soname}"
        if [[ "${slug}" == "xdna" && -d "${BUILD_DIR}/backends/xdna_kernels" ]]; then
          cp -a "${BUILD_DIR}/backends/xdna_kernels"             "${PAYLOAD_DIR}/${plug_pkg}/usr/lib/smoothllm/smoothinfer/backends/xdna_kernels"
        fi
        stage_licenses "${plug_pkg}"
      fi
    done
    ;;

  therock)
    TARGETS_SEMI="$(python3 -c 'import json,sys; print(";".join(json.loads(sys.argv[1])["therock_targets"]))' "${PLAN_JSON}")"
    cmake -S "${SRC_DIR}" -B "${BUILD_DIR}" -DCMAKE_BUILD_TYPE=Release \
      -DTHEROCK_AMDGPU_TARGETS="${TARGETS_SEMI}" \
      -DCMAKE_INSTALL_PREFIX="/opt/smoothllm/therock"
    cmake --build "${BUILD_DIR}" -j "${JOBS}"
    STAGE_ALL="${WORK_DIR}/therock-stage"
    rm -rf "${STAGE_ALL}"
    DESTDIR="${STAGE_ALL}" cmake --install "${BUILD_DIR}"

    # Split staged /opt/smoothllm/therock into base runtime + per-target packages
    base_pkg="smoothllm-rocm-therock"
    mkdir -p "${PAYLOAD_DIR}/${base_pkg}"
    cp -a "${STAGE_ALL}/." "${PAYLOAD_DIR}/${base_pkg}/"
    stage_licenses "${base_pkg}"

    IFS=';' read -r -a TARGET_ARR <<< "${TARGETS_SEMI}"
    for arch in "${TARGET_ARR[@]}"; do
      tpkg="smoothllm-rocm-therock-${arch}"
      troot="${PAYLOAD_DIR}/${tpkg}/opt/smoothllm/therock"
      mkdir -p "${troot}"
      # Move arch-specific device code objects and Tensile/rocBLAS libraries into per-target package
      while IFS= read -r -d '' match; do
        rel="${match#"${PAYLOAD_DIR}/${base_pkg}/opt/smoothllm/therock/"}"
        mkdir -p "$(dirname "${troot}/${rel}")"
        mv "${match}" "${troot}/${rel}"
      done < <(find "${PAYLOAD_DIR}/${base_pkg}/opt/smoothllm/therock" -type f -iname "*${arch}*" -print0 2>/dev/null)
      stage_licenses "${tpkg}"
    done
    ;;

  *)
    echo "error: unsupported component '${COMPONENT}'" >&2
    exit 2
    ;;
esac

"${SCRIPT_DIR}/build-backends.sh" \
  --component "${COMPONENT}" \
  --payload-dir "${PAYLOAD_DIR}" \
  --only-staged \
  --version "${VERSION}" \
  --out-dir "${OUT_DIR}"

"${SCRIPT_DIR}/build-backends.sh" --verify-debs "${OUT_DIR}"
