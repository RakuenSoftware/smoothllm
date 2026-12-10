#!/usr/bin/env bash
# Reversible AMD GPU DPM performance hook for the smoothllm-performance TuneD profile.
# Selects the COMPUTE power profile (5) while keeping power_dpm_force_performance_level
# at 'auto' so dynamic SCLK boost is preserved for persistent TP=2 serving (Radiance
# qwen4-iq6r 8x128k: +8.4% throughput / 680.4 tok/s at c=8 vs. DPM=high which caps
# SCLK boost). Cleanly restores default profile and 'auto' on stop.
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
        if [ "$mode" = "compute" ]; then
            if [ -w "$profile_file" ] && grep -qE '^[[:space:]]*5[[:space:]]+COMPUTE' "$profile_file" 2>/dev/null; then
                echo manual > "$dpm_file" 2>/dev/null || true
                echo 5 > "$profile_file" 2>/dev/null || true
            fi
            echo auto > "$dpm_file" 2>/dev/null || true
        else
            echo auto > "$dpm_file" 2>/dev/null || true
        fi
    done
}

case "${1:-}" in
    start)
        apply_amd_dpm compute
        ;;
    stop)
        apply_amd_dpm auto
        ;;
esac
exit 0
