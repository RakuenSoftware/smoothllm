#!/usr/bin/env bash
# Build a bootable hybrid BIOS+UEFI SmoothLLM Debian Trixie installer ISO.
# Remasters the official Debian Trixie amd64 netinst ISO using xorriso replay,
# embeds iso/preseed.cfg into install.amd/initrd.gz, and bundles SmoothLLM .deb packages.
#
# Usage:
#   iso/build-iso.sh --debs-dir <dir> --output <out.iso> [--base-iso <debian-netinst.iso>]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=iso/product.env
source "${SCRIPT_DIR}/product.env"

DEBS_DIR=""
OUTPUT_ISO=""
BASE_ISO=""
DEBIAN_ISO_BASE_URL="${DEBIAN_ISO_BASE_URL:-https://cdimage.debian.org/debian-cd/current/amd64/iso-cd}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --debs-dir)
      DEBS_DIR="$2"
      shift 2
      ;;
    --output|-o)
      OUTPUT_ISO="$2"
      shift 2
      ;;
    --base-iso)
      BASE_ISO="$2"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -z "$OUTPUT_ISO" ]]; then
  OUTPUT_ISO="${REPO_ROOT}/${PRODUCT_ID}-${PRODUCT_VERSION}-${DEBIAN_ARCH}.iso"
fi

for bin in xorriso cpio gzip curl sha512sum; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "ERROR: required tool '$bin' not found" >&2
    exit 2
  fi
done

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

if [[ -z "$BASE_ISO" ]]; then
  echo "==> Discovering latest Debian 13 (${DEBIAN_ARCH}) netinst ISO..."
  curl -fsSL "${DEBIAN_ISO_BASE_URL}/SHA512SUMS" -o "${WORKDIR}/SHA512SUMS"
  ISO_NAME="$(awk '/debian-13\.[0-9.]+-amd64-netinst\.iso$/ {print $2; exit}' "${WORKDIR}/SHA512SUMS")"
  if [[ -z "$ISO_NAME" ]]; then
    echo "ERROR: could not find debian-13.*-amd64-netinst.iso in SHA512SUMS" >&2
    exit 1
  fi
  echo "==> Downloading ${ISO_NAME}..."
  curl -fsSL "${DEBIAN_ISO_BASE_URL}/${ISO_NAME}" -o "${WORKDIR}/${ISO_NAME}"
  echo "==> Verifying SHA-512 checksum..."
  (cd "$WORKDIR" && grep " ${ISO_NAME}$" SHA512SUMS | sha512sum -c -)
  BASE_ISO="${WORKDIR}/${ISO_NAME}"
fi

echo "==> Extracting initrd images from base ISO..."
mkdir -p "${WORKDIR}/initrd" "${WORKDIR}/overlay/smoothllm/debs"
cp "${SCRIPT_DIR}/preseed.cfg" "${WORKDIR}/initrd/preseed.cfg"
(cd "${WORKDIR}/initrd" && printf 'preseed.cfg\n' | cpio -H newc -o --quiet | gzip -9) \
  > "${WORKDIR}/preseed.cpio.gz"

INITRD_UPDATES=()
for initrd_path in /install.amd/initrd.gz /install.amd/gtk/initrd.gz; do
  local_name="${initrd_path#/}"
  local_file="${WORKDIR}/initrd-${local_name//\//-}"
  if xorriso -osirrox on -indev "$BASE_ISO" -extract "$initrd_path" "$local_file" 2>/dev/null; then
    echo "==> Embedding preseed.cfg into ${initrd_path}..."
    cat "${WORKDIR}/preseed.cpio.gz" >> "$local_file"
    INITRD_UPDATES+=(-update "$local_file" "$initrd_path")
  fi
done

if [[ ${#INITRD_UPDATES[@]} -eq 0 ]]; then
  echo "ERROR: could not extract any initrd.gz from base ISO" >&2
  exit 1
fi

echo "==> Staging SmoothLLM overlay (/smoothllm)..."
cp "${SCRIPT_DIR}/product.env" "${WORKDIR}/overlay/smoothllm/product.env"
cp "${SCRIPT_DIR}/post-install.sh" "${WORKDIR}/overlay/smoothllm/post-install.sh"
chmod 0755 "${WORKDIR}/overlay/smoothllm/post-install.sh"
if [[ -n "$DEBS_DIR" ]] && compgen -G "${DEBS_DIR}/*.deb" >/dev/null; then
  cp "${DEBS_DIR}"/*.deb "${WORKDIR}/overlay/smoothllm/debs/"
fi

mkdir -p "$(dirname "$OUTPUT_ISO")"
rm -f "$OUTPUT_ISO"

echo "==> Building hybrid BIOS+UEFI SmoothLLM ISO: ${OUTPUT_ISO}"
xorriso -indev "$BASE_ISO" \
  -outdev "$OUTPUT_ISO" \
  -volid "SMOOTHLLM_${PRODUCT_VERSION//[^A-Za-z0-9]/_}" \
  -boot_image any replay \
  "${INITRD_UPDATES[@]}" \
  -map "${WORKDIR}/overlay/smoothllm" /smoothllm \
  -commit

echo "==> Verifying generated ISO table of contents..."
xorriso -indev "$OUTPUT_ISO" -find /smoothllm -exec lsdl --

echo "==> ISO build complete: ${OUTPUT_ISO}"
