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
"${CXX:-g++}" "${flags[@]}" -fPIC -shared -DSTT_USE_QNN=1 -DSTT_HAVE_QWEN_AR1=1 -DSTT_QWEN_STARTUP_PROBES=0 \
    "$native/stt_engine.cpp" -o engine.so
# Resolve the instrumented factory calls at run time. Other model implementations are unused.
"${CXX:-g++}" "${flags[@]}" -rdynamic "$root/tests/mobile/qwen3_ar1_cpu_fallback_test.cpp" ./engine.so \
    -Wl,--allow-shlib-undefined -o route_test
for mode in hotwords init-failure transcribe cancel healthy no-cpu cpu-failure generic; do
    ./route_test "$mode" "$work/fixture-$mode"
done
