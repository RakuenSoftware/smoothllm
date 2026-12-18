#!/usr/bin/env bash
# SmoothLLM physical compute smoke-test gate.
# Verifies device enumeration and (when --model and llama-cli are provided)
# actual greedy inference determinism across 3 repeats per docs/SCOPE.md.
#
# Usage:
#   scripts/smoke-test-compute.sh [--tuple tuples/0.1-gfx1100.json] [--model path/to/model.gguf] [--llama-cli /path/to/llama-cli]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

TUPLE_PATH=""
MODEL_PATH=""
LLAMA_CLI="${LLAMA_CLI:-llama-cli}"
if [[ -z "${ROCM_BIN:-}" ]]; then
  if [[ -d /opt/smoothllm/therock/bin ]]; then
    ROCM_BIN="/opt/smoothllm/therock/bin"
  elif [[ -d /opt/rocm/core-10.2/bin ]]; then
    ROCM_BIN="/opt/rocm/core-10.2/bin"
  else
    ROCM_BIN="/opt/smoothllm/therock/bin"
  fi
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tuple)
      TUPLE_PATH="$2"
      shift 2
      ;;
    --model)
      MODEL_PATH="$2"
      shift 2
      ;;
    --llama-cli)
      LLAMA_CLI="$2"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:$PYTHONPATH}"

echo "==> 1. System diagnostics"
python3 -m smoothllm.diag_cli inspect

if [[ -n "$TUPLE_PATH" ]]; then
  echo "==> 2. Release qualification gate (${TUPLE_PATH})"
  GATE_ARGS=(gate "$TUPLE_PATH")
  if command -v "$LLAMA_CLI" >/dev/null 2>&1; then
    GATE_ARGS+=(--binary "$(command -v "$LLAMA_CLI")")
  fi
  python3 -m smoothllm.diag_cli "${GATE_ARGS[@]}"
fi

echo "==> 3. Compute runtime enumeration"
if [[ -x "${ROCM_BIN}/rocminfo" ]]; then
  ROCMINFO="${ROCM_BIN}/rocminfo"
elif command -v rocminfo >/dev/null 2>&1; then
  ROCMINFO="$(command -v rocminfo)"
else
  ROCMINFO=""
fi

if [[ -n "$ROCMINFO" ]]; then
  echo "  Checking rocminfo (${ROCMINFO})..."
  rocminfo_out="$("$ROCMINFO")"
  if ! grep -q "Device Type:.*GPU" <<< "$rocminfo_out"; then
    echo "ERROR: rocminfo did not enumerate any GPU agent" >&2
    exit 1
  fi
  echo "  OK: rocminfo enumerated GPU agent(s)."
else
  echo "  SKIP: rocminfo not installed."
fi

if command -v vulkaninfo >/dev/null 2>&1; then
  echo "  Checking vulkaninfo..."
  vk_devices="$(vulkaninfo --summary 2>/dev/null | awk -F= '/deviceName/ {print $2}' | sed 's/^ *//')"
  if [[ -z "$vk_devices" ]]; then
    echo "ERROR: vulkaninfo enumerated no Vulkan devices" >&2
    exit 1
  fi
  echo "  OK: Vulkan devices:"
  while IFS= read -r dev; do
    echo "    - ${dev}"
  done <<< "$vk_devices"
else
  echo "  SKIP: vulkaninfo not installed."
fi

if [[ -n "$MODEL_PATH" ]]; then
  echo "==> 4. Greedy inference correctness gate (3 repeats)"
  if ! command -v "$LLAMA_CLI" >/dev/null 2>&1; then
    echo "ERROR: llama-cli not found: ${LLAMA_CLI}" >&2
    exit 1
  fi
  python3 - "$LLAMA_CLI" "$MODEL_PATH" <<'PY'
import json, sys
from pathlib import Path
from smoothllm.bench import run_correctness_gate

res = run_correctness_gate(llama_cli=sys.argv[1], model_path=Path(sys.argv[2]), repeats=3)
print(json.dumps(res, indent=2))
if not res.get("passed"):
    sys.exit(1)
PY
else
  echo "==> 4. Correctness gate skipped (pass --model <file.gguf> to run llama.cpp determinism check)"
fi

echo "==> Compute smoke-test gate completed successfully."
