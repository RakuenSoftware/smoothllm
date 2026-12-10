#!/bin/bash
# SmoothLLM embed hook for smoothiso build-iso.sh.
# Stages the SmoothLLM payload (package-manifest, metadata) into the installer
# initrd at /smoothllm/.
# Called with INITRD_TMP set to the initrd staging directory.
set -e

if [ -d "${SMOOTHLLM_PAYLOAD_DIR:-}" ]; then
    mkdir -p "${INITRD_TMP}/smoothllm"
    cp -a "${SMOOTHLLM_PAYLOAD_DIR}/." "${INITRD_TMP}/smoothllm/"
fi
