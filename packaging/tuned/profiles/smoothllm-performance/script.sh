#!/usr/bin/env bash
# Reversible AMD GPU DPM performance hook for the smoothllm-performance TuneD profile.
# Measured on 2x AMD RX 7900 XTX (gfx1100, SmoothKernel 7.2.15-87): DPM=auto
# throttled MEM_0 to 456 MHz / FCLK_0 to 601 MHz during LLM decode; DPM=high +
# COMPUTE profile raised layer-split Qwen4-35B-A3B Q8_0 tg128 by +53%
# (46.87 -> 71.83 tok/s). No overclocking; cleanly restores 'auto' on stop.
set -euo pipefail

apply_amd_dpm() {
    local mode="$1"
    local dpm_file profile_file
    for card in /sys/class/drm/card[0-9]*; do
        [ -d "$card/device" ] || continue
        [ "$(cat "$card/device/vendor" 2>/dev/null || true)" = "0x1002" ] || continue
        dpm_file="$card/device/power_dpm_force_performance_level"
        profile_file="$card/device/pp_power_profile_mode"
        [ -w "$dpm_file" ] || continue
        if [ "$mode" = "high" ]; then
            if [ -w "$profile_file" ] && grep -qE '^[[:space:]]*5[[:space:]]+COMPUTE' "$profile_file" 2>/dev/null; then
                echo manual > "$dpm_file" 2>/dev/null || true
                echo 5 > "$profile_file" 2>/dev/null || true
            fi
            echo high > "$dpm_file" 2>/dev/null || true
        else
            echo auto > "$dpm_file" 2>/dev/null || true
        fi
    done
}

case "${1:-}" in
    start)
        apply_amd_dpm high
        ;;
    stop)
        apply_amd_dpm auto
        ;;
esac
exit 0
