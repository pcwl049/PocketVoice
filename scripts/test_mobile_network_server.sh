#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
build="${1:-$root/build/mobile-tests/network-server}"
native="$root/src/mobile/app/src/main/cpp"
mkdir -p "$build/android"
cat > "$build/android/log.h" <<'HEADER'
#pragma once
#define ANDROID_LOG_INFO 4
#define ANDROID_LOG_ERROR 6
extern "C" int __android_log_print(int, const char*, const char*, ...);
HEADER

"${CXX:-g++}" -std=c++23 -pthread -DSTT_TEST_SHORT_WRITE -Wl,--wrap=send -I"$build" -I"$root/src/common" -I"$native" \
    "$root/tests/mobile/network_server_test.cpp" "$native/network.cpp" "$native/audio_job_queue.cpp" \
    -o "$build/network_server_test"
timeout --kill-after=2s 15s "$build/network_server_test"
echo "network_server_test passed"
