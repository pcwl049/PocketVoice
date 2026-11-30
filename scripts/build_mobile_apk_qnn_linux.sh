#!/usr/bin/env bash
# Linux build for the PocketVoice Android app (QNN variant).
# Gradle owns the Kotlin/Compose APK build; this script stages the QNN runtime
# libraries that are not CMake link targets and then invokes Gradle.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SDK="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-$HOME/tools/android-sdk}}"
NDK="${ANDROID_NDK_ROOT:-${NDK_PATH:-$SDK/ndk/29.0.14206865}}"
MOBILE_PROJECT="$ROOT_DIR/src/mobile"
APP_DIR="$MOBILE_PROJECT/app"
OUTPUT_DIR="$ROOT_DIR/build/mobile-linux"
FINAL_APK="$OUTPUT_DIR/PocketVoice-Android-qnn.apk"
JNI_DIR="$APP_DIR/src/main/jniLibs/arm64-v8a"
QNN_SDK="${QNN_SDK_ROOT:-${QAIRT_SDK_ROOT:-${QNN_SDK:-$HOME/tools/qairt/2.52.1.261105}}}"

if [ -z "$QNN_SDK" ] || [ ! -f "$QNN_SDK/include/QNN/QnnInterface.h" ]; then
    echo "[ERROR] QNN SDK headers not found. Set QNN_SDK_ROOT to a QAIRT/QNN SDK directory."
    exit 1
fi
export QNN_SDK_ROOT="$QNN_SDK"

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

rm -rf "$APP_DIR/src/main/jniLibs"
mkdir -p "$JNI_DIR" "$OUTPUT_DIR"
node "$ROOT_DIR/scripts/stage_android_qairt.js" "$JNI_DIR"

# Model packages normally live in the app's external model directory. If a
# verified model library is available locally, keep the old optional bundling
# behavior for offline/debug APKs.
SENSEVOICE_QNN_LIBMODEL="${STT_SENSEVOICE_QNN_LIBMODEL:-}"
if [ -z "$SENSEVOICE_QNN_LIBMODEL" ]; then
    SENSEVOICE_QNN_LIBMODEL="$ROOT_DIR/build/qnn-model-lib-android/sensevoice-act16-fixed-prompt-expanded-preserve-layout-restrict/libs/arm64-v8a/libmodel.so"
fi
if [ ! -f "$SENSEVOICE_QNN_LIBMODEL" ]; then
    SENSEVOICE_QNN_LIBMODEL="$ROOT_DIR/models/sensevoice/libmodel.so"
fi
if [ -f "$SENSEVOICE_QNN_LIBMODEL" ]; then
    if [ "${STT_SKIP_QNN_LIBMODEL_REPAIR:-0}" = "1" ]; then
        cp "$SENSEVOICE_QNN_LIBMODEL" "$JNI_DIR/libmodel.so"
    else
        FIXED_SENSEVOICE_QNN_LIBMODEL="$ROOT_DIR/build/qnn-model-fixed/libmodel.so"
        node "$ROOT_DIR/scripts/repair_qnn_libmodel_elf.js" \
            "$SENSEVOICE_QNN_LIBMODEL" "$FIXED_SENSEVOICE_QNN_LIBMODEL"
        cp "$FIXED_SENSEVOICE_QNN_LIBMODEL" "$JNI_DIR/libmodel.so"
    fi
fi

echo "=== [1/2] Build Kotlin/Compose APK (QNN) ==="
"$GRADLE_BIN" -p "$MOBILE_PROJECT" :app:assembleDebug --no-daemon -PsttUseQnn=true

SOURCE_APK="$APP_DIR/build/outputs/apk/debug/app-debug.apk"
if [ ! -f "$SOURCE_APK" ]; then
    echo "[ERROR] Gradle did not produce $SOURCE_APK"
    exit 1
fi

cp "$SOURCE_APK" "$FINAL_APK"
echo "=== [2/2] Build complete ==="
echo "Output: $FINAL_APK"
