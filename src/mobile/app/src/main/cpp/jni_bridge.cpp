#include <jni.h>
#include <android/log.h>
#include <string>
#include <thread>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <mutex>
#include <cstdlib>
#include <utility>
#include <sstream>
#if STT_STAGE_AUDIO_TRIAL
#include <filesystem>
#endif
#include "stt_engine.h"
#include "network.h"
#include "runtime_state.h"
#include "audio_job_queue.h"
#include "text_postprocess.h"
#include "local_history.h"
#include "wire_codec.h"

#define LOG_TAG "STT_Native"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN, LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)

static std::thread g_engineThread;
static std::atomic<bool> g_running{false};
static std::atomic<bool> g_serverReady{false};
static std::atomic<bool> g_starting{false};
static std::mutex g_threadMutex;
static std::mutex g_stopMutex;
static std::condition_variable g_stopCv;
static std::mutex g_errorMutex;
static std::mutex g_backendMutex;
static std::string g_modelDir;
static bool g_fireRedCpuOnly = false;
static std::string g_fallbackFireRedCpuDir;
static std::string g_nativeLibraryDir;
static std::string g_lastError;
static std::string g_backendName = "unknown";
static std::string g_activeModelDir;
static stt::RuntimeState g_runtimeState;
static stt::LocalHistory g_localHistory;
static std::atomic<bool> g_recognitionCacheEnabled{false};
static bool g_supervisedDecode = false;
static std::atomic<int64_t> g_decodeStartedNs{0};
static constexpr int64_t kDecodeExpired = -1;

static bool isCpuFallbackBackend(const std::string& backendName) {
    return backendName == "zipformer_ctc"
        || backendName == "paraformer"
        || backendName == "sensevoice_cpu"
        || backendName == "qwen3_asr_cpu"
        || backendName == "paraformer_xnnpack"
        || backendName == "paraformer_cpu"
        || backendName == "fire_red_asr2_ctc"
        || backendName == "fire_red_asr2_ctc_qnn_cpu";  // QNN EP unavailable, ORT fell back to CPU
}

using TimingClock = std::chrono::steady_clock;

static int64_t monotonicNs(TimingClock::time_point point) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(point.time_since_epoch()).count();
}

static void requestEngineStop();

static uint32_t senseVoiceTrialCapacity([[maybe_unused]] const stt::SttEngine& engine) noexcept {
#if STT_SENSEVOICE_CAPACITY_TRIAL
    if (engine.backendType() == stt::BackendType::SenseVoiceQnn) return 160000;
#endif
    return 0;
}

static void logSegmentTiming(const stt::AudioData& audio, TimingClock::time_point engineRun,
                             const char* stage, TimingClock::time_point timestamp,
                             const char* path = "none", const char* configuredBackend = "unknown") {
    // One Android process clock; these are not comparable to timestamps from the PC.
    const auto micros = [](TimingClock::time_point point) {
        return static_cast<long long>(std::chrono::duration_cast<std::chrono::microseconds>(
            point.time_since_epoch()).count());
    };
    LOGI("PV_TIMING run_us=%lld connection=%llu segment=%u final=%d stage=%s mono_us=%lld path=%s configured_backend=%s",
         micros(engineRun), static_cast<unsigned long long>(audio.connection_generation),
         audio.segment_id, static_cast<int>(audio.is_final), stage, micros(timestamp), path, configuredBackend);
}

static const char* audioQueueEventName(stt::AudioJobQueue::Event event) noexcept {
    using Event = stt::AudioJobQueue::Event;
    switch (event) {
    case Event::Enqueued: return "enqueued";
    case Event::Dequeued: return "dequeued";
    case Event::Inactive: return "inactive";
    case Event::Cleared: return "cleared";
    case Event::Cancelled: return "cancelled";
    case Event::Rejected: return "rejected";
    }
    return "unknown";
}

static void recognizeOneAudio(stt::SttEngine& engine, stt::NetworkServer& server, const stt::AudioData& audio,
                              TimingClock::time_point engineRun, const char* configuredBackend) {
    auto timing = [&](const char* stage, const char* path = "none") {
        logSegmentTiming(audio, engineRun, stage, TimingClock::now(), path, configuredBackend);
    };
    timing("worker_start");
    if (!g_running || !audio.request_active->load()) {
        timing("no_reply_inactive");
        return;
    }
    if (audio.sample_rate != 16000 || audio.channels != 1) {
        timing("no_reply_unsupported_audio");
        LOGE("Unsupported audio: %u Hz, %u channels", audio.sample_rate, audio.channels);
        server.rejectAudio(audio, stt::wire::AudioFailure::InvalidAudio);
        return;
    }
    const float duration = static_cast<float>(audio.samples.size()) / audio.sample_rate;
    LOGI("Audio cb: %.2f sec, %zu samples, segment=%u", duration, audio.samples.size(), audio.segment_id);

    if (audio.samples.size() < stt::minimumRecognitionSamples) {
        timing("no_reply_too_short");
        LOGI("  Too short, skipping");
        if (!audio.samples.empty()) server.rejectAudio(audio, stt::wire::AudioFailure::InvalidAudio);
        return;
    }

    if (const auto limit = senseVoiceTrialCapacity(engine); limit && audio.samples.size() > limit) {
        timing("no_reply_trial_capacity");
        server.rejectAudio(audio, stt::wire::AudioFailure::Capacity);
        return;
    }

    // The worker owns the queued PCM and has validated its basic format.
    server.acceptAudio(audio);
    if (!g_running || !audio.request_active->load()) {
        timing("no_reply_inactive");
        return;
    }
    auto cached = g_runtimeState.findCached(audio.samples.data(), audio.samples.size());
    if (!g_running || !audio.request_active->load()) {
        timing("no_reply_inactive", cached.hit ? "cache" : "none");
        return;
    }
    auto sendTimed = [&](const std::string& text, const std::string& emotion, const std::string& event,
                         const char* path) {
        const bool sent = text.empty() ? server.finishAudio(audio) : server.sendText(text, emotion, event, audio);
        // Empty text completes the segment without a Text packet.
        // A successful non-empty send is local write completion, not client receipt.
        timing(!sent ? "no_successful_reply" : text.empty() ? "no_reply_empty" : "reply_write_done", path);
        return sent;
    };
    auto retain = [&](const std::string& text) {
        if (audio.history_token && !text.empty() &&
            !g_localHistory.store(audio.history_token, audio.samples, text)) {
            timing("history_not_saved");
        }
    };
    if (cached.hit) {
        timing("cache_hit", "cache");
        if (sendTimed(cached.text, cached.emotion, cached.event, "cache")) {
            retain(cached.text);
            g_runtimeState.recordCacheHit(audio.samples.data(), audio.samples.size(), audio.sample_rate, cached.text);
            LOGI("Recognize cache hit: segment=%u", audio.segment_id);
        }
        return;
    }

    const auto recognizeStart = TimingClock::now();
    if (g_supervisedDecode) g_decodeStartedNs = monotonicNs(recognizeStart);
    auto outcome = engine.recognize(audio.samples, audio.request_active.get());
    const auto recognizeDone = TimingClock::now();
    if (g_supervisedDecode && g_decodeStartedNs.exchange(0) == kDecodeExpired) {
        audio.request_active->store(false);
        requestEngineStop();
        timing("no_reply_decode_timeout", "inference");
        return;
    }
    logSegmentTiming(audio, engineRun, "inference_done", recognizeDone, "inference", configuredBackend);
    if (!g_running || !audio.request_active->load()) {
        timing("no_reply_inactive", "inference");
        return;
    }
    auto recognizeMs = std::chrono::duration_cast<std::chrono::milliseconds>(recognizeDone - recognizeStart).count();

    if (outcome) {
        auto& result = *outcome;
        auto postprocessed = stt::postprocessRecognizedText(result.text);
        if (postprocessed.text != result.text) {
            LOGI("Postprocess: changed segment=%u", audio.segment_id);
            result.text = std::move(postprocessed.text);
        }

        if (!g_running) {
            timing("no_reply_inactive", "inference");
            return;
        }
        if (!sendTimed(result.text, result.emotion, result.event, "inference")) return;
        retain(result.text);
        g_runtimeState.recordRecognition(
            audio.samples.data(),
            audio.samples.size(),
            audio.sample_rate,
            static_cast<int>(recognizeMs),
            result.text,
            result.emotion,
            result.event);
        LOGI("Recognize OK in %lld ms: segment=%u", static_cast<long long>(recognizeMs), audio.segment_id);
    } else {
        const char* reason = "backend failure";
        switch (outcome.error()) {
            case stt::RecognitionError::InvalidAudio: reason = "invalid audio"; break;
            case stt::RecognitionError::NotInitialized: reason = "engine not initialized"; break;
            case stt::RecognitionError::Cancelled:
                timing("no_reply_cancelled", "inference");
                return;
            case stt::RecognitionError::BackendFailure: break;
        }
        timing("no_reply_inference_error", "inference");
        LOGE("Recognize failed in %lld ms: %s", static_cast<long long>(recognizeMs), reason);
        const auto capacity = engine.maxAudioSamples();
        const auto failure = capacity && audio.samples.size() > capacity
            ? stt::wire::AudioFailure::Capacity
            : outcome.error() == stt::RecognitionError::InvalidAudio ? stt::wire::AudioFailure::InvalidAudio
                                                                    : stt::wire::AudioFailure::DecodeFailed;
        server.rejectAudio(audio, failure);
    }
}

static void setLastError(const char* message) {
    std::lock_guard<std::mutex> lock(g_errorMutex);
    g_lastError = message;
}

static void setBackendSnapshot(const std::string& backendName, const std::string& modelDir) {
    std::lock_guard<std::mutex> lock(g_backendMutex);
    g_backendName = backendName.empty() ? "unknown" : backendName;
    g_activeModelDir = modelDir;
}

static std::pair<std::string, std::string> getBackendSnapshot() {
    std::lock_guard<std::mutex> lock(g_backendMutex);
    return {g_backendName, g_activeModelDir};
}

static std::string getStatusString() {
    if (g_starting) return "starting";
    if (g_serverReady) return "running";
    std::lock_guard<std::mutex> lock(g_errorMutex);
    if (!g_lastError.empty()) return "error: " + g_lastError;
    return "stopped";
}

static std::string escapeJson(const std::string& value) {
    std::ostringstream os;
    for (unsigned char c : value) {
        switch (c) {
            case '"': os << "\\\""; break;
            case '\\': os << "\\\\"; break;
            case '\b': os << "\\b"; break;
            case '\f': os << "\\f"; break;
            case '\n': os << "\\n"; break;
            case '\r': os << "\\r"; break;
            case '\t': os << "\\t"; break;
            default:
                if (c < 0x20) {
                    const char* digits = "0123456789abcdef";
                    os << "\\u00" << digits[(c >> 4) & 0x0f] << digits[c & 0x0f];
                } else {
                    os << static_cast<char>(c);
                }
        }
    }
    return os.str();
}

static std::string buildRuntimeSnapshotJson() {
    auto snapshot = g_runtimeState.snapshot();
    const auto [backendName, modelDir] = getBackendSnapshot();
    std::ostringstream os;
    os << "{";
    os << "\"backend\":\"" << escapeJson(backendName) << "\",";
    os << "\"modelDir\":\"" << escapeJson(modelDir) << "\",";
    os << "\"cpuFallback\":" << (isCpuFallbackBackend(backendName) ? "true" : "false") << ",";
    os << "\"lastText\":\"" << escapeJson(snapshot.lastText) << "\",";
    os << "\"lastAudioMs\":" << snapshot.lastAudioMs << ",";
    os << "\"lastRecognizeMs\":" << snapshot.lastRecognizeMs << ",";
    os << "\"lastUpdatedMs\":" << snapshot.lastUpdatedMs << ",";
    os << "\"totalRequests\":" << snapshot.totalRequests << ",";
    os << "\"cacheHits\":" << snapshot.cacheHits << ",";
    os << "\"cacheEnabled\":" << (g_recognitionCacheEnabled.load() ? "true" : "false") << ",";
    os << "\"history\":[";
    for (size_t i = 0; i < snapshot.history.size(); ++i) {
        const auto& item = snapshot.history[i];
        if (i > 0) os << ",";
        os << "{";
        os << "\"text\":\"" << escapeJson(item.text) << "\",";
        os << "\"audioMs\":" << item.audioMs << ",";
        os << "\"recognizeMs\":" << item.recognizeMs << ",";
        os << "\"updatedMs\":" << item.updatedMs << ",";
        os << "\"cacheHit\":" << (item.cacheHit ? "true" : "false");
        os << "}";
    }
    os << "]}";
    return os.str();
}

static void requestEngineStop() {
    {
        std::lock_guard lock(g_stopMutex);
        g_running = false;
    }
    g_stopCv.notify_all();
}

static void stopEngineThreadLocked() {
    requestEngineStop();
    if (g_engineThread.joinable()) {
        g_engineThread.join();
    }
    g_starting = false;
    g_serverReady = false;
}

static void runEngine() {
    LOGI("Engine thread started");
    g_serverReady = false;
    g_starting = true;

    stt::SttEngine engine;
    std::string modelDir = g_modelDir;
    bool initialized = engine.init(modelDir, g_nativeLibraryDir, g_fireRedCpuOnly);
    if (!initialized && g_running && !g_fallbackFireRedCpuDir.empty()) {
        LOGW("Primary recognizer failed to initialize; trying FireRed CPU");
        modelDir = g_fallbackFireRedCpuDir;
        initialized = engine.init(modelDir, "", true);
    }
    if (!g_running) return;
    if (!initialized) {
        LOGE("Failed to init engine");
        setLastError("engine init failed");
        g_running = false;
        g_starting = false;
        return;
    }
    // AR1 may fall back to the CPU per request, but the effective route is not
    // exposed by recognize(). A cached result must not mask route recovery.
    g_runtimeState.beginRecognizer(engine.backendType() != stt::BackendType::Qwen3Ar1Qnn);
    const std::string configuredBackend = engine.backendName();
    setBackendSnapshot(configuredBackend, modelDir);
    LOGI("Recognizer backend: %s", configuredBackend.c_str());

    stt::NetworkServer server;
    const auto budget = engine.tokenBudget();
    const auto trialCapacity = senseVoiceTrialCapacity(engine);
    if (trialCapacity) LOGI("SenseVoice capacity trial: %u samples", trialCapacity);
    server.setAudioCapacity(trialCapacity ? trialCapacity : engine.maxAudioSamples(), budget.preferredSamples);
#if STT_STAGE_AUDIO_TRIAL
    std::error_code markerError;
    server.setStagedAudioEnabled(std::filesystem::is_regular_file(
        std::filesystem::path(modelDir) / "ar1-stage-audio.txt", markerError));
#endif
    if (!server.setProfileOffer({configuredBackend, budget.modelWidth, budget.contextTokens, budget.maxNewTokens})) {
        LOGE("Recognizer profile unavailable");
    }
    const auto engineRun = TimingClock::now();
    const auto queueRunUs = std::chrono::duration_cast<std::chrono::microseconds>(engineRun.time_since_epoch()).count();
    constexpr size_t queueCapacity = 1;
    stt::AudioJobQueue audioQueue(queueCapacity, [queueRunUs](const stt::AudioJobQueue::Observation& event) noexcept {
        LOGI("PV_QUEUE run_us=%lld seq=%llu job=%llu connection=%llu segment=%u final=%d event=%s pending=%zu mono_ns=%lld",
             static_cast<long long>(queueRunUs), static_cast<unsigned long long>(event.sequence),
             static_cast<unsigned long long>(event.job), static_cast<unsigned long long>(event.connection),
             event.segment, static_cast<int>(event.final), audioQueueEventName(event.event), event.pending,
             static_cast<long long>(event.monotonicNs));
    });
    LOGI("PV_QUEUE_BEGIN run_us=%lld capacity=%zu", static_cast<long long>(queueRunUs), queueCapacity);
    server.setAudioCallback([&audioQueue, &server, engineRun](stt::AudioData audio) {
        logSegmentTiming(audio, engineRun, "network_callback", TimingClock::now());
        if (!g_running) {
            logSegmentTiming(audio, engineRun, "no_reply_stopped", TimingClock::now());
            server.rejectAudio(audio, stt::wire::AudioFailure::Stopped);
            return;
        }
        if (audio.is_final) audio.history_token = g_localHistory.token();
        if (!audioQueue.tryPush(std::move(audio))) {
            logSegmentTiming(audio, engineRun, "no_reply_queue_rejected", TimingClock::now());
            const float duration = audio.sample_rate ? static_cast<float>(audio.samples.size()) / audio.sample_rate : 0.0f;
            LOGI("Audio queue full, dropping %.2f sec, %zu samples, segment=%u", duration, audio.samples.size(), audio.segment_id);
            server.rejectAudio(audio, stt::wire::AudioFailure::Busy);
        }
    });

    if (!server.start(27000)) {
        LOGE("Failed to start server on port 27000");
        setLastError("server start failed");
        g_running = false;
        g_starting = false;
        return;
    }

    std::thread recognizerWorker([&]() {
        stt::AudioData audio;
        while (audioQueue.waitPop(audio)) {
            recognizeOneAudio(engine, server, audio, engineRun, configuredBackend.c_str());
            server.finishAudio(audio);
        }
        LOGI("Recognizer worker stopped");
    });

    {
        std::lock_guard lock(g_stopMutex);
        if (g_running) {
            LOGI("Server listening on port 27000");
            g_serverReady = true;
            setLastError("");
            g_starting = false;
        }
    }

    {
        std::unique_lock lock(g_stopMutex);
        while (!g_stopCv.wait_for(lock, std::chrono::minutes(1), [] { return !g_running; })) {
            lock.unlock();
            if (g_localHistory.token() && !g_localHistory.expire()) {
                LOGE("Local history expiration unavailable");
            }
            lock.lock();
        }
    }

    audioQueue.cancel();
    server.stop();
    if (recognizerWorker.joinable()) {
        recognizerWorker.join();
    }
    LOGI("PV_QUEUE_END run_us=%lld events=%llu pending=%zu", static_cast<long long>(queueRunUs),
         static_cast<unsigned long long>(audioQueue.observationCount()), audioQueue.size());
    g_runtimeState.clearSession();
    g_serverReady = false;
    LOGI("Engine thread stopped");
}

extern "C" {

JNIEXPORT jboolean JNICALL
Java_com_stt_mobile_MainActivity_nativeSupportsQwenAr1(JNIEnv*, jclass) {
#if STT_HAVE_QWEN_AR1
    return JNI_TRUE;
#else
    return JNI_FALSE;
#endif
}

JNIEXPORT jboolean JNICALL
Java_com_stt_mobile_MainActivity_nativeInit(JNIEnv* env, jobject /*thiz*/, jstring modelDir, jstring nativeLibraryDir,
                                           jboolean fireRedCpuOnly, jstring fallbackFireRedCpuDir) {
    const char* dir = env->GetStringUTFChars(modelDir, nullptr);
    g_modelDir = dir;
    env->ReleaseStringUTFChars(modelDir, dir);

    const char* libDir = env->GetStringUTFChars(nativeLibraryDir, nullptr);
    g_nativeLibraryDir = libDir;
    env->ReleaseStringUTFChars(nativeLibraryDir, libDir);
    g_fireRedCpuOnly = fireRedCpuOnly == JNI_TRUE;
    const char* fallback = env->GetStringUTFChars(fallbackFireRedCpuDir, nullptr);
    g_fallbackFireRedCpuDir = g_fireRedCpuOnly ? "" : fallback;
    env->ReleaseStringUTFChars(fallbackFireRedCpuDir, fallback);

    if (!g_nativeLibraryDir.empty()) {
        std::string dspPath = g_nativeLibraryDir + ";" + g_modelDir
            + ";/vendor/dsp/cdsp;/vendor/lib/rfsa/adsp;/system/lib/rfsa/adsp;/dsp";
        setenv("ADSP_LIBRARY_PATH", dspPath.c_str(), 1);
        setenv("LD_LIBRARY_PATH", g_nativeLibraryDir.c_str(), 1);
        LOGI("ADSP_LIBRARY_PATH: %s", dspPath.c_str());
    }
    setLastError("");
    setBackendSnapshot("unknown", "");
    LOGI("nativeInit: %s", g_modelDir.c_str());
    return JNI_TRUE;
}

JNIEXPORT void JNICALL
Java_com_stt_mobile_MainActivity_nativeStart(JNIEnv* /*env*/, jobject /*thiz*/) {
    std::lock_guard<std::mutex> lock(g_threadMutex);
    if (g_running || g_starting) return;
    if (g_engineThread.joinable()) {
        g_engineThread.join();
    }
    setLastError("");
    g_decodeStartedNs = 0;
    g_serverReady = false;
    g_starting = true;
    g_running = true;
    g_engineThread = std::thread(runEngine);
}

JNIEXPORT void JNICALL
Java_com_stt_mobile_MainActivity_nativeEnableDecodeWatchdog(JNIEnv*, jclass) {
    // Called once on the isolated worker before it starts the native engine thread.
    g_supervisedDecode = true;
}

JNIEXPORT jlong JNICALL
Java_com_stt_mobile_MainActivity_nativeStopOverdueDecode(JNIEnv*, jclass, jlong timeoutMs) {
    auto started = g_decodeStartedNs.load();
    if (timeoutMs <= 0 || started <= 0 || !g_running) return 0;
    const auto elapsedMs = (monotonicNs(TimingClock::now()) - started) / 1'000'000;
    if (elapsedMs < timeoutMs || !g_decodeStartedNs.compare_exchange_strong(started, kDecodeExpired)) return 0;
    requestEngineStop();
    return elapsedMs;
}

JNIEXPORT void JNICALL
Java_com_stt_mobile_MainActivity_nativeStop(JNIEnv* /*env*/, jobject /*thiz*/) {
    LOGI("nativeStop");
    std::lock_guard<std::mutex> lock(g_threadMutex);
    stopEngineThreadLocked();
}

JNIEXPORT jstring JNICALL
Java_com_stt_mobile_MainActivity_nativeGetStatus(JNIEnv* env, jobject /*thiz*/) {
    std::string status = getStatusString();
    return env->NewStringUTF(status.c_str());
}

JNIEXPORT jstring JNICALL
Java_com_stt_mobile_MainActivity_nativeGetRuntimeSnapshot(JNIEnv* env, jobject /*thiz*/) {
    std::string json = buildRuntimeSnapshotJson();
    return env->NewStringUTF(json.c_str());
}

JNIEXPORT void JNICALL
Java_com_stt_mobile_MainActivity_nativeSetRecognitionCacheEnabled(JNIEnv* /*env*/, jobject /*thiz*/, jboolean enabled) {
    const bool value = enabled == JNI_TRUE;
    g_recognitionCacheEnabled = value;
    g_runtimeState.setRecognitionCacheEnabled(value);
    LOGI("Recognition cache %s", value ? "enabled" : "disabled");
}

JNIEXPORT jboolean JNICALL
Java_com_stt_mobile_MainActivity_nativeOpenLocalHistory(JNIEnv* env, jclass, jstring path) {
    const char* directory = env->GetStringUTFChars(path, nullptr);
    if (!directory) return JNI_FALSE;
    const bool opened = g_localHistory.open(directory);
    env->ReleaseStringUTFChars(path, directory);
    return opened ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT jboolean JNICALL
Java_com_stt_mobile_MainActivity_nativeSetLocalHistoryEnabled(JNIEnv*, jclass, jboolean enabled) {
    return g_localHistory.setEnabled(enabled == JNI_TRUE) ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT jboolean JNICALL
Java_com_stt_mobile_MainActivity_nativeWithdrawLocalHistory(JNIEnv* env, jclass, jstring path) {
    const char* directory = env->GetStringUTFChars(path, nullptr);
    if (!directory) return JNI_FALSE;
    const bool withdrawn = g_localHistory.withdraw(directory);
    env->ReleaseStringUTFChars(path, directory);
    return withdrawn ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT jboolean JNICALL
Java_com_stt_mobile_MainActivity_nativeIsLocalHistoryEnabled(JNIEnv*, jclass) {
    return g_localHistory.token() ? JNI_TRUE : JNI_FALSE;
}

}
