#!/bin/bash
# Build a SmoothLLM installer ISO via the shared RakuenSoftware/smoothiso builder.
#
# Usage: ./iso/build-iso.sh <version>
#
# All product configuration lives in iso/product.env and iso/smoothkernel-version;
# SmoothLLM-specific hooks live under iso/hooks/.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION="${1:?Usage: ./iso/build-iso.sh <version>}"

SMOOTHISO_DIR="${SMOOTHISO_DIR:-${PROJECT_DIR}/../smoothiso}"
SMOOTHKERNEL_DIR="${SMOOTHKERNEL_DIR:-${PROJECT_DIR}/../smoothkernel/out}"
SMOOTHLLM_DEBS_DIR="${SMOOTHLLM_DEBS_DIR:-${PROJECT_DIR}/release-debs}"
DEB_ARCH="${DEB_ARCH:-amd64}"

if [ ! -x "${SMOOTHISO_DIR}/build-product-iso.sh" ]; then
    echo "ERROR: smoothiso/build-product-iso.sh not found at ${SMOOTHISO_DIR}" >&2
    exit 1
fi

exec "${SMOOTHISO_DIR}/build-product-iso.sh" \
    --product-dir "$PROJECT_DIR" \
    --version "$VERSION" \
    --arch "$DEB_ARCH" \
    --smoothkernel-dir "$SMOOTHKERNEL_DIR" \
    --debs-dir "$SMOOTHLLM_DEBS_DIR"
