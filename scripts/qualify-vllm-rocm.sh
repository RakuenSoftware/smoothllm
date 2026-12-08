#!/usr/bin/env bash
# Milestone 0.2 vLLM (ROCm) qualification harness.
# Records an immutable runtime manifest, audits live /proc/<pid>/maps reachability
# of an unmodified upstream vLLM server (recording bundled wheel vs host ROCm libs),
# and runs streaming TTFT / p50/p95/p99 ITL benchmarks across concurrency levels.
#
# Usage:
#   scripts/qualify-vllm-rocm.sh --url http://127.0.0.1:8000/v1/chat/completions --model <model-id> --output-dir <dir> [--vllm-pid <pid>]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

URL=""
MODEL=""
OUT_DIR=""
VLLM_PID=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url)
      URL="$2"
      shift 2
      ;;
    --model)
      MODEL="$2"
      shift 2
      ;;
    --output-dir|-o)
      OUT_DIR="$2"
      shift 2
      ;;
    --vllm-pid)
      VLLM_PID="$2"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -z "$URL" || -z "$MODEL" || -z "$OUT_DIR" ]]; then
  echo "Usage: qualify-vllm-rocm.sh --url <url> --model <model> --output-dir <dir> [--vllm-pid <pid>]" >&2
  exit 2
fi

export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$OUT_DIR"

echo "==> 1. Recording immutable driver/runtime manifest"
python3 -m smoothllm.diag_cli runtime-manifest -o "${OUT_DIR}/runtime-manifest.json"

if [[ -n "$VLLM_PID" ]]; then
  echo "==> 2. Auditing live vLLM process /proc/${VLLM_PID}/maps (wheel vs host ROCm reachability)"
  python3 -m smoothllm.diag_cli abi --pid "$VLLM_PID" --json > "${OUT_DIR}/vllm-abi-maps.json"
fi

echo "==> 3. Running Milestone 0.2 serving qualification matrix (c=1, c=4, c=16)"
for spec in "interactive_c1:10:1" "moderate_c4:16:4" "concurrent_c16:32:16"; do
  IFS=":" read -r name reqs conc <<< "$spec"
  echo "  -> ${name} (requests=${reqs}, concurrency=${conc})"
  python3 -m smoothllm.bench_cli serve \
    --url "$URL" \
    --model "$MODEL" \
    --requests "$reqs" \
    --concurrency "$conc" \
    --warmup 2 \
    -o "${OUT_DIR}/${name}.json"
done

echo "==> vLLM (ROCm) qualification artifacts written to ${OUT_DIR}"
