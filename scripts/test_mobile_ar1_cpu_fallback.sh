#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
native="$root/src/mobile/app/src/main/cpp"
sherpa="${SHERPA_INCLUDE:-$root/third_party/sherpa-onnx-src}"
knf="${KNF_INCLUDE:-$sherpa/build-android-arm64-v8a/_deps/kaldi_native_fbank-src}"
base="${1:-$root/build/mobile-tests/cpu-fallback}"
mkdir -p "$base"
work=$(mktemp -d "$base/run-XXXXXXXX")
cd "$work"
mkdir -p android sherpa-onnx/csrc
cat > android/log.h <<'HEADER'
#pragma once
#define ANDROID_LOG_INFO 4
#define ANDROID_LOG_WARN 5
#define ANDROID_LOG_ERROR 6
int __android_log_print(int, const char*, const char*, ...);
HEADER
# The Whisper frontend is never executed in this dispatcher test.
printf '#pragma once\nnamespace sherpa_onnx { void NormalizeWhisperFeatures(float*,int,int); }\n' > sherpa-onnx/csrc/math.h
flags=(-std=c++23 -I. "-I$native" "-I$sherpa" "-I$knf" -DSHERPA_C_API_HAS_QNN_FIELDS=1)
"${CXX:-g++}" "${flags[@]}" -fPIC -shared -DSTT_USE_QNN=1 -DSTT_HAVE_QWEN_AR1=1 -DSTT_QWEN_STARTUP_PROBES=0 -DSTT_QWEN_CPU_CACHE_TRIAL=1 \
    "$native/stt_engine.cpp" -o engine.so
# Resolve the instrumented factory calls at run time. Other model implementations are unused.
"${CXX:-g++}" "${flags[@]}" -rdynamic "$root/tests/mobile/qwen3_ar1_cpu_fallback_test.cpp" ./engine.so \
    -Wl,--allow-shlib-undefined -o route_test
for mode in hotwords hotwords-at-limit oversized-hotwords null-hotwords generic-oversized-hotwords oversized-hotwords-fallback \
            init-failure transcribe cancel healthy no-cpu cpu-failure generic firered-cpu fresh reuse prewarm prewarm-failure; do
    ./route_test "$mode" "$work/fixture-$mode"
done
if [[ ${PV_TEST_JNI_STOP:-0} == 1 ]]; then
    jni_include="${JNI_INCLUDE:-}"
    if [[ -z "$jni_include" ]]; then
        jdk="${JAVA_HOME:-$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")}"
        jni_include="$jdk/include"
    fi
    if [[ ! -f "$jni_include/jni.h" ]]; then
        echo "Set JNI_INCLUDE to the directory containing jni.h" >&2
        exit 1
    fi
    "${CXX:-g++}" "${flags[@]}" -DPV_TEST_JNI_STOP -DSTT_HAVE_QWEN_AR1=1 \
        "-I$root/src/common" "-I$jni_include" "-I$jni_include/linux" -pthread -rdynamic \
        "$root/tests/mobile/qwen3_ar1_cpu_fallback_test.cpp" "$native/network.cpp" \
        "$native/audio_job_queue.cpp" "$native/runtime_state.cpp" "$native/text_postprocess.cpp" \
        "$native/local_history.cpp" ./engine.so -Wl,--allow-shlib-undefined -o jni_stop_test
    # The real JNI worker binds the normal service port, so isolate its loopback.
    for mode in jni-stop-cold jni-stop-warm jni-start-failure jni-start-bind-failure jni-start-stop jni-start-stop-after-bind \
                jni-start-firered-fallback jni-stop-firered-fallback jni-decode-timeout; do
        timeout 20s unshare -Urn sh -c 'ip link set lo up && exec "$@"' sh \
            ./jni_stop_test "$mode" "$work/fixture-$mode"
    done
fi
mkdir no-trial
"${CXX:-g++}" "${flags[@]}" -fPIC -shared -DSTT_USE_QNN=1 -DSTT_HAVE_QWEN_AR1=1 -DSTT_QWEN_STARTUP_PROBES=0 \
    "$native/stt_engine.cpp" -o no-trial/engine.so
(cd no-trial && ../route_test fresh-marker "$work/fixture-fresh-marker")
