#!/usr/bin/env bash
# Reversible AMD GPU DPM performance hook for the smoothllm-performance TuneD profile.
# Selects the COMPUTE power profile (5) while keeping power_dpm_force_performance_level
# at 'auto' so dynamic SCLK boost is preserved for persistent TP=2 serving (Radiance
# qwen4-iq6r 8x128k: +8.4% throughput / 680.4 tok/s at c=8 vs. DPM=high which caps
# SCLK boost). Saves per-card DPM and active power profile on start and restores both
# on stop, delegating to smoothllm.power when installed.
set -euo pipefail

STATE_FILE="/run/smoothllm-amd-dpm-state.json"

PCIE_PM_STATE_DIR="/run/smoothllm-pcie-pm-state"

disable_accelerator_runtime_pm() {
    mkdir -p "$PCIE_PM_STATE_DIR"
    local node dev_dir ctrl key prev
    for node in /sys/class/drm/card[0-9]* /sys/class/accel/accel[0-9]*; do
        dev_dir="$node/device"
        ctrl="$dev_dir/power/control"
        [ -w "$ctrl" ] || continue
        key="$(basename "$(readlink -f "$dev_dir" 2>/dev/null || echo "$node")")"
        if [ ! -f "$PCIE_PM_STATE_DIR/$key" ]; then
            prev="$(cat "$ctrl" 2>/dev/null || echo auto)"
            printf '%s\n' "$prev" > "$PCIE_PM_STATE_DIR/$key"
        fi
        echo on > "$ctrl" 2>/dev/null || true
    done
}

restore_accelerator_runtime_pm() {
    [ -d "$PCIE_PM_STATE_DIR" ] || return 0
    local node dev_dir ctrl key prev
    for node in /sys/class/drm/card[0-9]* /sys/class/accel/accel[0-9]*; do
        dev_dir="$node/device"
        ctrl="$dev_dir/power/control"
        [ -w "$ctrl" ] || continue
        key="$(basename "$(readlink -f "$dev_dir" 2>/dev/null || echo "$node")")"
        if [ -f "$PCIE_PM_STATE_DIR/$key" ]; then
            prev="$(cat "$PCIE_PM_STATE_DIR/$key" 2>/dev/null || echo auto)"
            echo "${prev:-auto}" > "$ctrl" 2>/dev/null || true
            rm -f "$PCIE_PM_STATE_DIR/$key"
        fi
    done
}

if command -v python3 >/dev/null 2>&1 && python3 -c "import smoothllm.power" >/dev/null 2>&1; then
    case "${1:-}" in
        start)
            python3 -c "from pathlib import Path; from smoothllm.power import apply_amd_dpm_policy, apply_persisted_gpu_settings; apply_amd_dpm_policy('compute_auto', state_path=Path('$STATE_FILE')); apply_persisted_gpu_settings()"
            disable_accelerator_runtime_pm
            ;;
        stop)
            restore_accelerator_runtime_pm
            python3 -c "from pathlib import Path; from smoothllm.power import restore_amd_dpm_state; restore_amd_dpm_state(state_path=Path('$STATE_FILE'))"
            ;;
    esac
    exit 0
fi

# Fallback shell path when smoothllm Python package is not installed
STATE_DIR="/run/smoothllm-amd-dpm-state"

save_and_apply_compute() {
    mkdir -p "$STATE_DIR"
    local dpm_file profile_file card_name prev_dpm prev_prof
    for card in /sys/class/drm/card[0-9]*; do
        [ -d "$card/device" ] || continue
        [ "$(cat "$card/device/vendor" 2>/dev/null || true)" = "0x1002" ] || continue
        dpm_file="$card/device/power_dpm_force_performance_level"
        profile_file="$card/device/pp_power_profile_mode"
        [ -w "$dpm_file" ] || continue
        card_name="$(basename "$card")"
        prev_dpm="$(cat "$dpm_file" 2>/dev/null || echo auto)"
        prev_prof="$(awk '/\*/ {print $1; exit}' "$profile_file" 2>/dev/null || true)"
        if [ ! -f "$STATE_DIR/$card_name" ]; then
            printf '%s %s\n' "$prev_dpm" "${prev_prof:-}" > "$STATE_DIR/$card_name"
        fi
        if [ -w "$profile_file" ] && grep -qE '^[[:space:]]*5[[:space:]]+COMPUTE' "$profile_file" 2>/dev/null; then
            echo manual > "$dpm_file" 2>/dev/null || true
            echo 5 > "$profile_file" 2>/dev/null || true
        fi
        echo auto > "$dpm_file" 2>/dev/null || true
    done
}

restore_saved_state() {
    local dpm_file profile_file card_name prev_dpm prev_prof
    for card in /sys/class/drm/card[0-9]*; do
        [ -d "$card/device" ] || continue
        [ "$(cat "$card/device/vendor" 2>/dev/null || true)" = "0x1002" ] || continue
        dpm_file="$card/device/power_dpm_force_performance_level"
        profile_file="$card/device/pp_power_profile_mode"
        [ -w "$dpm_file" ] || continue
        card_name="$(basename "$card")"
        prev_dpm="auto"
        prev_prof=""
        if [ -f "$STATE_DIR/$card_name" ]; then
            read -r prev_dpm prev_prof < "$STATE_DIR/$card_name" || true
            rm -f "$STATE_DIR/$card_name"
        fi
        if [ -n "$prev_prof" ] && [ -w "$profile_file" ]; then
            echo manual > "$dpm_file" 2>/dev/null || true
            echo "$prev_prof" > "$profile_file" 2>/dev/null || true
        fi
        echo "${prev_dpm:-auto}" > "$dpm_file" 2>/dev/null || true
    done
}

case "${1:-}" in
    start)
        save_and_apply_compute
        disable_accelerator_runtime_pm
        ;;
    stop)
        restore_accelerator_runtime_pm
        restore_saved_state
        ;;
esac
exit 0
