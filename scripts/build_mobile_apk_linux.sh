#!/usr/bin/env bash
# Linux build for the PocketVoice Android app (CPU variant).
# The Android UI is Kotlin/Jetpack Compose, so Gradle owns Kotlin, Java,
# resources, native CMake, dexing, signing, and APK packaging.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SDK="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-$HOME/tools/android-sdk}}"
NDK="${ANDROID_NDK_ROOT:-${NDK_PATH:-$SDK/ndk/27.2.12479018}}"
MOBILE_PROJECT="$ROOT_DIR/src/mobile"
APP_DIR="$MOBILE_PROJECT/app"
OUTPUT_DIR="$ROOT_DIR/build/mobile-linux"
FINAL_APK="$OUTPUT_DIR/PocketVoice-Android-cpu.apk"

for path in \
    "$SDK/platforms/android-34/android.jar" \
    "$NDK/build/cmake/android.toolchain.cmake" \
    "$MOBILE_PROJECT/settings.gradle" \
    "$MOBILE_PROJECT/gradlew"; do
    if [ ! -e "$path" ]; then
        echo "[ERROR] Missing Android build prerequisite: $path"
        exit 1
    fi
done

if [ -z "${JAVA_HOME:-}" ] && [ -d "$HOME/tools/jdk17/usr/lib/jvm/java-17-openjdk-amd64" ]; then
    export JAVA_HOME="$HOME/tools/jdk17/usr/lib/jvm/java-17-openjdk-amd64"
fi

GRADLE_BIN="${GRADLE_BIN:-}"
if [ -z "$GRADLE_BIN" ] && [ -x "$HOME/tools/gradle-8.6/bin/gradle" ]; then
    GRADLE_BIN="$HOME/tools/gradle-8.6/bin/gradle"
fi
if [ -z "$GRADLE_BIN" ]; then
    GRADLE_BIN="$MOBILE_PROJECT/gradlew"
fi
if [ ! -x "$GRADLE_BIN" ]; then
    echo "[ERROR] Gradle executable not found: $GRADLE_BIN"
    exit 1
fi

export ANDROID_HOME="$SDK"
export ANDROID_SDK_ROOT="$SDK"
export ANDROID_NDK_ROOT="$NDK"

# Do not let a previous QNN build leak runtime libraries into the CPU APK.
rm -rf "$APP_DIR/src/main/jniLibs"
mkdir -p "$OUTPUT_DIR"

echo "=== [1/2] Build Kotlin/Compose APK (CPU) ==="
"$GRADLE_BIN" -p "$MOBILE_PROJECT" :app:assembleDebug --no-daemon -PsttUseQnn=false

SOURCE_APK="$APP_DIR/build/outputs/apk/debug/app-debug.apk"
if [ ! -f "$SOURCE_APK" ]; then
    echo "[ERROR] Gradle did not produce $SOURCE_APK"
    exit 1
fi

cp "$SOURCE_APK" "$FINAL_APK"
echo "=== [2/2] Build complete ==="
echo "Output: $FINAL_APK"
