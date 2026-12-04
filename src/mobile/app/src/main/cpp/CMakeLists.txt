cmake_minimum_required(VERSION 3.22.1)
project("stt_native")

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
option(STT_QWEN_STARTUP_PROBES "Run experimental Qwen decoder diagnostics at startup" OFF)
option(STT_QWEN_CPU_CACHE_TRIAL "Enable the isolated Qwen AR1 CPU lifetime trial" OFF)
option(STT_QWEN_REPEAT_ABORT_TRIAL "Enable the isolated Qwen AR1 repeat abort trial" OFF)
option(STT_STAGE_AUDIO_TRIAL "Enable the isolated staged PCM trial" OFF)
option(STT_SENSEVOICE_CAPACITY_TRIAL "Advertise the ten-second SenseVoice QNN trial capacity" OFF)
option(STT_USE_QNN "Link against sherpa-onnx QNN Android libraries" OFF)

if(STT_QWEN_CPU_CACHE_TRIAL)
    add_compile_definitions(STT_QWEN_CPU_CACHE_TRIAL=1)
endif()
if(STT_QWEN_REPEAT_ABORT_TRIAL)
    set_property(SOURCE qwen3_ar1_backend.cpp APPEND PROPERTY COMPILE_DEFINITIONS STT_QWEN_REPEAT_ABORT_TRIAL=1)
endif()
if(STT_STAGE_AUDIO_TRIAL)
    set_property(SOURCE jni_bridge.cpp APPEND PROPERTY COMPILE_DEFINITIONS STT_STAGE_AUDIO_TRIAL=1)
endif()
if(STT_SENSEVOICE_CAPACITY_TRIAL AND STT_USE_QNN)
    set_property(SOURCE jni_bridge.cpp APPEND PROPERTY COMPILE_DEFINITIONS STT_SENSEVOICE_CAPACITY_TRIAL=1)
endif()

set(SHERPA_ONNX_DIR "${CMAKE_SOURCE_DIR}/../../../../../../third_party")
set(SHERPA_ONNX_ANDROID_LIB_DIR "${SHERPA_ONNX_DIR}/lib/android/${ANDROID_ABI}")
if(STT_USE_QNN)
    set(SHERPA_ONNX_ANDROID_LIB_DIR "${SHERPA_ONNX_DIR}/lib/android/${ANDROID_ABI}-qnn")
    add_compile_definitions(STT_USE_QNN=1)
    # The QNN-enabled sherpa-onnx C-API exposes qnn_* fields.
    add_compile_definitions(SHERPA_C_API_HAS_QNN_FIELDS=1)
endif()

include_directories(
    ${CMAKE_SOURCE_DIR}
    ${CMAKE_SOURCE_DIR}/../../../../../../src/common
    ${SHERPA_ONNX_DIR}/sherpa-onnx-src
    ${SHERPA_ONNX_DIR}/sherpa-onnx-v1.12.39-win-x64-shared-MD-Release/include
    ${CMAKE_SOURCE_DIR}/../../../../../../build/qnn-android/headers
    ${CMAKE_SOURCE_DIR}/../../../../../../build/qnn-android/_deps/eigen-src
    ${CMAKE_SOURCE_DIR}/../../../../../../build/qnn-android/_deps/json-src/include
    # Linux fallbacks: use the sherpa-onnx-src CMake deps directly when
    # build/qnn-android has not been prepared (Windows .bat flow creates it).
    ${SHERPA_ONNX_DIR}/sherpa-onnx-src/build-android-arm64-v8a/_deps/eigen-src
    ${SHERPA_ONNX_DIR}/sherpa-onnx-src/build-android-arm64-v8a/_deps/json-src/include
)

set(KALDI_NATIVE_FBANK_SRC_DIR "${SHERPA_ONNX_DIR}/sherpa-onnx-src/build-android-arm64-v8a/_deps/kaldi_native_fbank-src/kaldi-native-fbank")
set(KISSFFT_SRC_DIR "${SHERPA_ONNX_DIR}/sherpa-onnx-src/build-android-arm64-v8a/_deps/kissfft-src")

include_directories(
    ${KALDI_NATIVE_FBANK_SRC_DIR}
    ${SHERPA_ONNX_DIR}/sherpa-onnx-src/build-android-arm64-v8a/_deps/kaldi_native_fbank-src
    ${KISSFFT_SRC_DIR}
)

add_library(sherpa-onnx-c-api SHARED IMPORTED)
set_target_properties(sherpa-onnx-c-api PROPERTIES
    IMPORTED_LOCATION ${SHERPA_ONNX_ANDROID_LIB_DIR}/libsherpa-onnx-c-api.so
)

add_library(onnxruntime SHARED IMPORTED)
set_target_properties(onnxruntime PROPERTIES
    IMPORTED_LOCATION ${SHERPA_ONNX_ANDROID_LIB_DIR}/libonnxruntime.so
)

# Preserve the vendor sources' established dialect. The C KissFFT sources
# retain the NDK C toolchain defaults; no C++ flags are injected into C.
add_library(stt_vendor_objects OBJECT
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/feature-fbank.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/feature-functions.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/feature-mfcc.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/feature-raw-audio-samples.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/feature-window.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/kaldi-math.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/mel-computations.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/online-feature.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/rfft.cc
    ${KALDI_NATIVE_FBANK_SRC_DIR}/csrc/whisper-feature.cc
    ${KISSFFT_SRC_DIR}/kiss_fft.c
    ${KISSFFT_SRC_DIR}/kiss_fftr.c
    ${SHERPA_ONNX_DIR}/sherpa-onnx-src/sherpa-onnx/csrc/file-utils.cc
    ${SHERPA_ONNX_DIR}/sherpa-onnx-src/sherpa-onnx/csrc/math.cc
    ${SHERPA_ONNX_DIR}/sherpa-onnx-src/sherpa-onnx/csrc/qwen-asr-tokenizer.cc
)
set_target_properties(stt_vendor_objects PROPERTIES
    CXX_STANDARD 20
    CXX_EXTENSIONS ON
    POSITION_INDEPENDENT_CODE ON
)

add_library(stt_native SHARED
    audio_job_queue.cpp
    audio_job_queue.h
    stt_engine.cpp
    stt_engine.h
    qwen3_tokenizer.cpp
    qwen3_tokenizer.h
    network.cpp
    network.h
    text_postprocess.cpp
    text_postprocess.h
    runtime_state.cpp
    runtime_state.h
    local_history.cpp
    jni_bridge.cpp
    $<TARGET_OBJECTS:stt_vendor_objects>
)

if(STT_USE_QNN)
    target_compile_definitions(stt_native PRIVATE STT_QWEN_STARTUP_PROBES=$<BOOL:${STT_QWEN_STARTUP_PROBES}>)
    target_sources(stt_native PRIVATE
        qwen3_qnn_backend.cpp
        qwen3_qnn_backend.h
        firered_ctc_qnn_backend.cpp
        firered_ctc_qnn_backend.h
        fire_red_qnn_model_lib_backend.cpp
        fire_red_qnn_model_lib_backend.h
    )
endif()

# Optional QNN SDK headers for qwen3_qnn_backend.cpp local development.
set(QNN_SDK_ROOT "$ENV{QNN_SDK_ROOT}" CACHE PATH "Qualcomm QNN SDK root")
set(QAIRT_SDK_ROOT "$ENV{QAIRT_SDK_ROOT}" CACHE PATH "Alternative Qualcomm AI Runtime SDK root")
if(QNN_SDK_ROOT)
    set(QNN_SDK_DIR "${QNN_SDK_ROOT}")
else()
    set(QNN_SDK_DIR "${QAIRT_SDK_ROOT}")
endif()
if(STT_USE_QNN AND QNN_SDK_DIR AND EXISTS "${QNN_SDK_DIR}/include/QNN")
    set(QNN_INCLUDE_DIR "${QNN_SDK_DIR}/include/QNN")
    set(QNN_SAMPLE_INCLUDE_DIR "${QNN_SDK_DIR}/examples/QNN/SampleApp/SampleApp/src")
    target_include_directories(stt_native PRIVATE
        ${QNN_INCLUDE_DIR}
        ${QNN_SAMPLE_INCLUDE_DIR}
        ${QNN_SAMPLE_INCLUDE_DIR}/WrapperUtils
    )
endif()

# The split AR1 contexts are validated with QAIRT 2.52.1 (QNN Core API 2.41).
if(STT_USE_QNN AND EXISTS "${QNN_INCLUDE_DIR}/QnnCommon.h")
    file(STRINGS "${QNN_INCLUDE_DIR}/QnnCommon.h" qnn_api_minor
         REGEX "^#define[ \t]+QNN_API_VERSION_MINOR[ \t]+[0-9]+")
    string(REGEX MATCH "[0-9]+$" qnn_api_minor "${qnn_api_minor}")
    if(qnn_api_minor GREATER_EQUAL 41)
        target_compile_definitions(stt_native PRIVATE STT_HAVE_QWEN_AR1=1)
        target_sources(stt_native PRIVATE qwen3_ar1_backend.cpp qwen3_ar1_backend.h)
        target_include_directories(stt_native PRIVATE
            "${QNN_INCLUDE_DIR}/HTP"
            "${CMAKE_CURRENT_SOURCE_DIR}/../../../../../../research/qwen3-ar1")
        set_source_files_properties(qwen3_ar1_backend.cpp PROPERTIES COMPILE_OPTIONS "-O3;-ffp-contract=off")
    endif()
endif()

target_link_libraries(stt_native
    sherpa-onnx-c-api
    onnxruntime
    android
    log
)
