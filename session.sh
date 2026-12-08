#!/usr/bin/env bash
set -euo pipefail
mode="${1:?pass pulse or pipewire}"
export QA_PULSE_BACKEND="$mode"
probe_path="$(cd "$(dirname "$0")" && pwd)/mixer.py"
[[ "$(id -u)" != 0 ]]
runtime="$(mktemp -d)"
export XDG_RUNTIME_DIR="$runtime" XDG_CONFIG_HOME="$runtime/config" XDG_STATE_HOME="$runtime/state" XDG_CACHE_HOME="$runtime/cache"
export PULSE_SERVER="unix:$runtime/pulse/native"
export PIPEWIRE_REMOTE="pipewire-0"
chmod 700 "$runtime"
mkdir -m 700 -p "$runtime/pulse"
pids=()
cleanup() {
    for ((i=${#pids[@]}-1;i>=0;i--)); do kill "${pids[i]}" 2>/dev/null || true; done
    wait || true
}
trap cleanup EXIT
case "$mode" in
    pulse)
        pulseaudio -n --daemonize=no --exit-idle-time=-1 --disallow-exit --log-target=stderr \
            --load="module-native-protocol-unix socket=$runtime/pulse/native" \
            --load="module-null-sink sink_name=qa_main rate=48000" >"$runtime/pulse.log" 2>&1 &
        pids+=("$!")
        ;;
    pipewire)
        pipewire >"$runtime/pw.log" 2>&1 & pids+=("$!")
        for i in {1..40}; do [[ -S "$runtime/pipewire-0" ]] && break; sleep .1; done
        wireplumber >"$runtime/wp.log" 2>&1 & pids+=("$!")
        pipewire-pulse >"$runtime/pwp.log" 2>&1 & pids+=("$!")
        ;;
    *) exit 2 ;;
esac
ready=0
for i in {1..80}; do
    if pactl info >/dev/null 2>&1; then ready=1; break; fi
    sleep .1
done
if [[ "$ready" != 1 ]]; then cat "$runtime"/*.log; exit 1; fi
if [[ "$mode" == pipewire ]]; then
    pactl load-module module-null-sink sink_name=qa_main rate=48000 >/dev/null
fi
for i in {1..50}; do
    if pactl set-default-sink qa_main; then break; fi
    sleep .2
done
[[ "$(pactl get-default-sink)" == qa_main ]]
pactl info
python3 "$probe_path"
