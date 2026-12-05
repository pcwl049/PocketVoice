#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
build="${1:-$root/build/mobile-tests/utterance-vote}"
native="$root/src/mobile/app/src/main/cpp"
: "${QNN_HEADERS:?Set QNN_HEADERS to the QAIRT include/QNN directory}"
mkdir -p "$build/android"

cat > "$build/android/log.h" <<'HEADER'
#pragma once
#define ANDROID_LOG_INFO 4
#define ANDROID_LOG_WARN 5
int __android_log_print(int, const char*, const char*, ...);
HEADER
cat > "$build/android/thermal.h" <<'HEADER'
#pragma once
typedef enum AThermalStatus {
    ATHERMAL_STATUS_ERROR = -1,
    ATHERMAL_STATUS_NONE = 0,
    ATHERMAL_STATUS_LIGHT = 1,
    ATHERMAL_STATUS_MODERATE = 2,
    ATHERMAL_STATUS_SEVERE = 3,
} AThermalStatus;
HEADER

"${CXX:-g++}" -std=c++20 -I"$build" -isystem "$QNN_HEADERS" -I"$native" \
    "$root/tests/mobile/qwen3_ar1_utterance_vote_test.cpp" -o "$build/utterance_vote_test"
"$build/utterance_vote_test"
echo "qwen3_ar1_utterance_vote_test passed"
