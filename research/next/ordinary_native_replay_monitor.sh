#!/system/bin/sh
# Run as adb shell from a fresh, verified PocketVoice staging directory.
set -eu
root=$1
mode=$2
case "$root" in
    /data/local/tmp/pv-ordinary-replay-*) ;;
    *) exit 2 ;;
esac
case "$mode" in
    1) limit=120 ;;
    60) limit=3700 ;;
    *) exit 2 ;;
esac
out="$root/run-$mode"
mkdir "$out"

dsp="$root/lib;$root/model;/vendor/dsp/cdsp;/vendor/lib/rfsa/adsp;/system/lib/rfsa/adsp;/dsp"
timeout "$limit" env LD_LIBRARY_PATH="$root/lib" ADSP_LIBRARY_PATH="$dsp" \
    "$root/ordinary-native-replay" "$root/model" "$root/lib" \
    "$root/input-$mode.s16le" "$root/windows-$mode.txt" >"$out/requests.log" 2>"$out/errors.log" &
runner=$!

probe_pid() {
    sed -n '1s/^pid=\([0-9][0-9]*\) .*/\1/p' "$out/requests.log"
}

stop_probe() {
    pid=$(probe_pid)
    if [ -n "$pid" ] && [ "$(readlink "/proc/$pid/exe")" = "$root/ordinary-native-replay" ]; then
        kill -TERM "$pid" 2>/dev/null || true
    fi
}

trap 'stop_probe' HUP INT TERM
while kill -0 "$runner" 2>/dev/null; do
    read -r uptime _ </proc/uptime
    pid=$(probe_pid)
    rss=unavailable
    pss=unavailable
    if [ -n "$pid" ] && [ -r "/proc/$pid/status" ]; then
        rss=$(awk '/^VmRSS:/ { print $2 }' "/proc/$pid/status" 2>/dev/null || true)
        pss=$(awk '/^Pss:/ { print $2; exit }' "/proc/$pid/smaps_rollup" 2>/dev/null || true)
    fi
    battery=$(dumpsys battery)
    charge=$(printf '%s\n' "$battery" | awk '/^[[:space:]]*level:/ { print $2; exit }')
    capacity=$(printf '%s\n' "$battery" | awk '/^[[:space:]]*Capacity level:/ { print $3; exit }')
    temperature=$(printf '%s\n' "$battery" | awk '/^[[:space:]]*temperature:/ { print $2; exit }')
    thermal=$(dumpsys thermalservice | awk '/Thermal Status:/ && !seen++ { print $3 }')
    display=$(dumpsys power | awk '/mWakefulness=/ && !seen++ { sub(/.*mWakefulness=/, ""); print }')
    last=$(sed -n '/^request=/p' "$out/requests.log" | tail -1 | cut -d ' ' -f 1)
    printf 'uptime=%s pid=%s rss_kib=%s pss_kib=%s battery_pct=%s temp_deci_c=%s thermal=%s wakefulness=%s %s\n' \
        "$uptime" "$pid" "${rss:-unavailable}" "${pss:-unavailable}" "$charge" "$temperature" \
        "$thermal" "$display" "$last" | tee -a "$out/resources.log"
    reason=
    if [ "${thermal:-0}" -ge 3 ]; then
        reason="thermal_status=$thermal"
    elif [ "${capacity:-3}" -lt 3 ]; then
        reason="battery_capacity_level=$capacity battery_pct=$charge"
    elif pidof com.stt.mobile >/dev/null; then
        reason=daily_app_started
    fi
    if [ -n "$reason" ]; then
        printf 'stopped_by_device_state: %s\n' "$reason" | tee "$out/stop-reason.txt"
        stop_probe
        break
    fi
    sleep 15
done

status=0
wait "$runner" || status=$?
printf '%s\n' "$status" >"$out/exit.txt"
tail -n 2 "$out/requests.log"
exit "$status"
