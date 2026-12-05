// Exercise the real engine dispatcher with filesystem fixtures and instrumented backend factories.
#include "stt_engine.h"
#include "qwen3_ar1_backend.h"
#include "qwen3_qnn_backend.h"
#include "qwen3_tokenizer.h"
#include "sherpa-onnx/c-api/c-api.h"
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#if defined(PV_TEST_JNI_STOP)
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include "jni_busy_stop_fixture.h"
#endif
namespace fs = std::filesystem;
static std::string mode;
static int ar1Starts, legacyStarts, cpuStarts;
static int cpuStops, streamStarts, streamStops;
static bool failCpuInit, cancelCpuInit, failCpuResult;
static std::atomic<bool> running{true};
static fs::path cpu;
#if defined(PV_TEST_JNI_STOP)
static fs::path senseVoice;
static int senseVoiceStarts;
#endif
static void require(bool x) {
    if (!x)
        throw std::runtime_error("routing assertion failed: " + mode);
}
int __android_log_print(int, const char *, const char *format, ...) {
#if defined(PV_TEST_JNI_STOP)
    if (std::strcmp(format, "Server listening on port 27000") == 0) ++readinessLogCount;
    if (std::strcmp(format, "Server started on port %d") == 0) ++listenerLogCount;
    if (std::strncmp(format, "PV_QUEUE", 8) == 0 && std::getenv("PV_TEST_QUEUE_LOG")) {
        char message[256];
        std::va_list arguments;
        va_start(arguments, format);
        const int length = std::vsnprintf(message, sizeof(message), format, arguments);
        va_end(arguments);
        if (length < 0 || static_cast<size_t>(length) >= sizeof(message)) std::abort();
        std::fprintf(stderr, "12-05 00:00:00.000 %d 0 I STT_Native: %s\n", getpid(), message);
    }
#else
    (void)format;
#endif
    return 0;
}
namespace stt {
struct Qwen3QnnBackend::Impl {};
Qwen3QnnBackend::Qwen3QnnBackend() = default;
Qwen3QnnBackend::~Qwen3QnnBackend() = default;
bool Qwen3QnnBackend::init(const std::string &, const std::string &) {
    ++legacyStarts;
    return false;
}
struct Qwen3Ar1Backend::Impl {};
Qwen3Ar1Backend::Qwen3Ar1Backend() = default;
Qwen3Ar1Backend::~Qwen3Ar1Backend() = default;
uint32_t Qwen3Ar1Backend::maxAudioSamples() const noexcept { return 128000; }
RecognitionTokenBudget Qwen3Ar1Backend::tokenBudget() const noexcept { return {}; }
bool Qwen3Ar1Backend::init(const std::string &, const std::string &) {
    ++ar1Starts;
#if defined(PV_TEST_JNI_STOP)
    if (!controlledStartup()) return false;
#endif
    return mode != "init-failure" && mode != "no-cpu" && mode != "cpu-failure";
}
std::optional<std::vector<int>> Qwen3Ar1Backend::transcribe(std::span<const float>,
                                                            const std::atomic<bool> *) {
    if (mode == "cancel")
        running = false;
    if (mode == "healthy")
        return std::vector<int>{151704, 1, 151645};
    return {};
}
Qwen3Tokenizer::Qwen3Tokenizer() = default;
Qwen3Tokenizer::~Qwen3Tokenizer() = default;
bool Qwen3Tokenizer::load(const std::string &) { return true; }
int Qwen3Tokenizer::getTokenId(const std::string &) const { return 151704; }
std::string Qwen3Tokenizer::decode(const std::vector<int64_t> &) const { return "HTP"; }
} // namespace stt
int32_t SherpaOnnxFileExists(const char *path) { return fs::exists(path); }
struct SherpaOnnxOfflineRecognizer {};
struct SherpaOnnxOfflineStream {};
const SherpaOnnxOfflineRecognizer *
SherpaOnnxCreateOfflineRecognizer(const SherpaOnnxOfflineRecognizerConfig *cfg) {
#if defined(PV_TEST_JNI_STOP)
    if (std::strcmp(cfg->model_config.provider, "qnn") == 0) {
        ++senseVoiceStarts;
        require(fs::path(cfg->model_config.sense_voice.qnn_context_binary) == senseVoice / "model.bin");
        return mode == "jni-stop-firered-fallback" && controlledStartup() ? new SherpaOnnxOfflineRecognizer : nullptr;
    }
#endif
    ++cpuStarts;
    require(std::string(cfg->model_config.provider) == "cpu");
    if (mode == "firered-cpu" || mode == "jni-start-firered-fallback" || mode == "jni-stop-firered-fallback") {
        require(fs::path(cfg->model_config.fire_red_asr_ctc.model) == cpu / "model.int8.onnx" &&
                fs::path(cfg->model_config.tokens) == cpu / "tokens.txt");
    } else {
        require(fs::path(cfg->model_config.qwen3_asr.encoder) == cpu / "encoder.int8.onnx");
    }
    if (mode == "hotwords")
        require(cfg->model_config.qwen3_asr.hotwords &&
                std::string(cfg->model_config.qwen3_asr.hotwords) == "fixture");
    if (mode == "hotwords-at-limit")
        require(cfg->model_config.qwen3_asr.hotwords && std::strlen(cfg->model_config.qwen3_asr.hotwords) == 4096);
    if (mode == "generic-oversized-hotwords" || mode == "oversized-hotwords-fallback")
        require(cfg->model_config.qwen3_asr.hotwords == nullptr);
    if (cancelCpuInit) running = false;
    return mode == "cpu-failure" || failCpuInit ? nullptr : new SherpaOnnxOfflineRecognizer;
}
void SherpaOnnxDestroyOfflineRecognizer(const SherpaOnnxOfflineRecognizer *recognizer) {
    require(streamStarts == streamStops);
    ++cpuStops;
    delete recognizer;
}
const SherpaOnnxOfflineStream *SherpaOnnxCreateOfflineStream(const SherpaOnnxOfflineRecognizer *) {
    ++streamStarts;
    return new SherpaOnnxOfflineStream;
}
void SherpaOnnxAcceptWaveformOffline(const SherpaOnnxOfflineStream *, int32_t, const float *, int32_t) {}
void SherpaOnnxDecodeOfflineStream(const SherpaOnnxOfflineRecognizer *, const SherpaOnnxOfflineStream *) {
#if defined(PV_TEST_JNI_STOP)
    busyStopDecode();
#endif
}
const SherpaOnnxOfflineRecognizerResult *SherpaOnnxGetOfflineStreamResult(const SherpaOnnxOfflineStream *) {
    static SherpaOnnxOfflineRecognizerResult result{};
#if defined(PV_TEST_JNI_STOP)
    result.text = blockedDecodeResult ? "stale" : "CPU";
#else
    result.text = "CPU";
#endif
    return failCpuResult ? nullptr : &result;
}
void SherpaOnnxDestroyOfflineRecognizerResult(const SherpaOnnxOfflineRecognizerResult *) {}
void SherpaOnnxDestroyOfflineStream(const SherpaOnnxOfflineStream *stream) {
    ++streamStops;
    delete stream;
}
int main(int argc, char **argv) try {
    if (argc != 3)
        return 2;
    mode = argv[1];
    fs::path root = argv[2], ar1 = root / "ar1";
    cpu = root / "qwen3-asr-0.6b";
    auto touch = [](fs::path f) {
        fs::create_directories(f.parent_path());
        std::ofstream(f).put(' ');
    };
#if defined(PV_TEST_JNI_STOP)
    if (mode == "jni-start-firered-fallback" || mode == "jni-stop-firered-fallback") {
        senseVoice = root / "sensevoice";
        touch(senseVoice / "model.bin");
        touch(senseVoice / "tokens.txt");
        cpu = root / "fire-red-asr2-ctc";
        touch(cpu / "model.int8.onnx");
        touch(cpu / "tokens.txt");
        g_fallbackFireRedCpuDir = cpu.string();
        if (mode == "jni-stop-firered-fallback") {
            runStartupLifecycle(senseVoice.string(), false, true, 0);
            require(cpuStarts == 0 && senseVoiceStarts == 2 && listenerLogCount == 1 && readinessLogCount == 1);
        } else {
            g_modelDir = senseVoice.string();
            startJniWorker();
            require(getBackendSnapshot() == std::pair(std::string("fire_red_asr2_ctc"), cpu.string()));
            Client client(0);
            client.sendPacket(wire::encodeControl(wire::ControlKind::ProfileRequest, 0));
            const auto [header, body] = client.receive();
            const auto profile = wire::decodeProfileOffer(header, wire::asBytes(body));
            require(profile && profile->backend == "fire_red_asr2_ctc");
            client.sendAudio(1);
            client.expectControl(wire::ControlKind::Accepted, 1);
            client.expectText(1);
            Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
            client.expectClosed();
            require(cpuStarts == 1 && cpuStops == 1 && senseVoiceStarts == 1 &&
                    listenerLogCount == 1 && readinessLogCount == 1);
        }
        std::cout << mode << ": " << cpuStarts << " CPU initialization(s)\n";
        return 0;
    }
#endif
    if (mode == "firered-cpu") {
        cpu = root / "fire-red-asr2-ctc";
        for (const auto* file : {"model.int8.onnx", "tokens.txt", "model.onnx", "libmodel.so", "qwen3_ar1.txt"}) {
            touch(cpu / file);
        }
        stt::SttEngine engine;
        require(engine.init(cpu.string(), "", true));
        require(engine.backendType() == stt::BackendType::FireRedAsr2Ctc && cpuStarts == 1 && ar1Starts == 0);
        fs::remove(cpu / "model.int8.onnx");
        require(!engine.init(cpu.string(), "", true));
        require(!engine.isInitialized() && cpuStarts == 1 && ar1Starts == 0);
        require(engine.init(cpu.string(), ""));
        require(engine.backendType() == stt::BackendType::Qwen3Ar1Qnn && ar1Starts == 1);
        return 0;
    }
    touch(ar1 / "qwen3_ar1.txt");
    if (mode != "no-cpu")
        for (auto file :
             {"conv_frontend.onnx", "encoder.int8.onnx", "decoder.int8.onnx", "tokenizer/vocab.json"})
            touch(cpu / file);
    for (auto file : {"decoder-w4/libmodel.so", "encoder/libmodel.so", "conv_frontend/libmodel.so",
                      "tokenizer/vocab.json"})
        touch(root / "qwen3-asr-0.6b-qnn" / file);
    if (mode == "hotwords")
        std::ofstream(cpu / "qwen3_hotwords.txt") << "fixture";
    if (mode == "hotwords-at-limit")
        std::ofstream(cpu / "qwen3_hotwords.txt", std::ios::binary) << std::string(4096, 'x');
    if (mode == "oversized-hotwords" || mode == "generic-oversized-hotwords" || mode == "oversized-hotwords-fallback")
        std::ofstream(cpu / "qwen3_hotwords.txt", std::ios::binary) << std::string(4097, 'x');
    if (mode == "null-hotwords")
        std::ofstream(cpu / "qwen3_hotwords.txt", std::ios::binary).write("\0fixture", 8);
    const bool prewarm = mode == "prewarm" || mode == "prewarm-failure";
    if (mode == "reuse" || mode == "fresh-marker" || mode == "oversized-hotwords-fallback" || prewarm)
        touch(ar1 / "ar1-cache-cpu-fallback.txt");
    if (prewarm || mode == "fresh-marker")
        touch(ar1 / "ar1-prewarm-cpu-fallback.txt");
#if defined(PV_TEST_JNI_STOP)
    if (mode == "jni-start-stop-after-bind") {
        runStopAfterBind(ar1.string());
        std::cout << mode << ": native STOP prevented late readiness after bind; retry was ready\n";
        return 0;
    }
    if (mode == "jni-start-bind-failure") {
        runBindFailure(ar1.string());
        std::cout << mode << ": occupied port was reported and retry opened the listener\n";
        return 0;
    }
    if (mode == "jni-start-failure" || mode == "jni-start-stop") {
        failCpuInit = mode == "jni-start-failure";
        runStartupLifecycle(ar1.string(), failCpuInit);
        std::cout << mode << ": no early readiness; start was cleared and retry accepted a connection\n";
        return 0;
    }
    if (mode == "jni-stop-cold" || mode == "jni-stop-warm" || mode == "jni-decode-timeout") {
        const bool warm = mode == "jni-stop-warm";
        if (warm) touch(ar1 / "ar1-cache-cpu-fallback.txt");
        runBusyStop(ar1.string(), warm, mode == "jni-decode-timeout");
        require(cpuStarts == 2 && cpuStops == 2);
        require(streamStarts == (warm ? 3 : 2) && streamStarts == streamStops);
        std::cout << mode << ": Busy, old EOF before STOP return, restart accepted reused id, "
                  << cpuStarts << " recognizers and " << streamStarts << " streams released\n";
        return 0;
    }
#endif
    stt::SttEngine engine;
    failCpuInit = mode == "prewarm-failure";
    const bool generic = mode == "generic" || mode == "generic-oversized-hotwords";
    bool ok = engine.init(generic ? cpu.string() : ar1.string(), "");
    if (prewarm) {
        require(ok && cpuStarts == 1 && streamStarts == 0 && engine.backendName() == "qwen3_asr_ar1_qnn");
        const bool failedAttempt = failCpuInit;
        failCpuInit = false;
        float sample = 0;
        const auto result = engine.recognize(std::span<const float>(&sample, 1), &running);
        require(result && result->text == "CPU" && streamStarts == 1 && streamStops == 1);
        require(cpuStarts == (failedAttempt ? 2 : 1));
        return 0;
    }
    if (mode == "reuse" || mode == "fresh" || mode == "fresh-marker") {
        require(ok && cpuStarts == 0);
        float sample = 0;
        auto call = [&] { return engine.recognize(std::span<const float>(&sample, 1), &running); };
        auto good = [&] {
            auto result = call();
            require(result && result->text == "CPU" && streamStarts == streamStops);
        };
        good();
        good();
        if (mode != "reuse") {
            require(cpuStarts == 2 && cpuStops == 2 && streamStarts == 2);
            return 0;
        }
        require(cpuStarts == 1 && cpuStops == 0 && streamStarts == 2);
        std::ofstream(cpu / "cpu_threads.txt") << 3;
        good();
        require(cpuStarts == 2 && cpuStops == 1);
        failCpuResult = true;
        auto failed = call();
        require(!failed && failed.error() == stt::RecognitionError::BackendFailure && cpuStops == 2);
        failCpuResult = false;
        failCpuInit = true;
        failed = call();
        require(!failed && failed.error() == stt::RecognitionError::BackendFailure && cpuStarts == 3);
        failCpuInit = false;
        cancelCpuInit = true;
        const int previousStreams = streamStarts;
        auto cancelled = call();
        require(!cancelled && cancelled.error() == stt::RecognitionError::Cancelled
                && streamStarts == previousStreams && cpuStops == 3);
        running = true;
        cancelCpuInit = false;
        good();
        require(cpuStarts == 5 && cpuStops == 3);
        require(engine.init(ar1.string(), "") && cpuStops == 4);
        good();
        require(cpuStarts == 6 && cpuStops == 4 && engine.backendName() == "qwen3_asr_ar1_qnn");
        return 0;
    }
    if (ok && (mode == "transcribe" || mode == "cancel" || mode == "healthy" || mode == "oversized-hotwords-fallback")) {
        float sample = 0;
        auto result = engine.recognize(std::span<const float>(&sample, 1), &running);
        if (mode == "cancel")
            require(!result && result.error() == stt::RecognitionError::Cancelled);
        else
            require(result && result->text == (mode == "healthy" ? "HTP" : "CPU"));
        require(engine.backendName() == "qwen3_asr_ar1_qnn");
    }
    std::cout << mode << " init=" << ok << " ar1=" << ar1Starts << " legacy=" << legacyStarts
              << " cpu=" << cpuStarts << std::endl;
    require(ok == (mode != "no-cpu" && mode != "cpu-failure"));
    const bool explicitHotwords = mode == "hotwords" || mode == "hotwords-at-limit";
    require(legacyStarts == generic && ar1Starts == (!explicitHotwords && !generic));
    require(cpuStarts == (mode != "cancel" && mode != "healthy" && mode != "no-cpu"
                          && mode != "oversized-hotwords" && mode != "null-hotwords"));
} catch (const std::exception &error) {
    std::cerr << error.what() << "\n";
    return 1;
}
