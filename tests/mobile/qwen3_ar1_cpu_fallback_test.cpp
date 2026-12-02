// Exercise the real engine dispatcher with filesystem fixtures and instrumented backend factories.
#include "stt_engine.h"
#include "qwen3_ar1_backend.h"
#include "qwen3_qnn_backend.h"
#include "qwen3_tokenizer.h"
#include "sherpa-onnx/c-api/c-api.h"
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
namespace fs = std::filesystem;
static std::string mode;
static int ar1Starts, legacyStarts, cpuStarts;
static std::atomic<bool> running{true};
static fs::path cpu;
static void require(bool x) {
    if (!x)
        throw std::runtime_error("routing assertion failed: " + mode);
}
int __android_log_print(int, const char *, const char *, ...) { return 0; }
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
bool Qwen3Ar1Backend::init(const std::string &, const std::string &) {
    ++ar1Starts;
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
    ++cpuStarts;
    require(std::string(cfg->model_config.provider) == "cpu" &&
            fs::path(cfg->model_config.qwen3_asr.encoder) == cpu / "encoder.int8.onnx");
    if (mode == "hotwords")
        require(cfg->model_config.qwen3_asr.hotwords &&
                std::string(cfg->model_config.qwen3_asr.hotwords) == "fixture");
    static SherpaOnnxOfflineRecognizer rec;
    return mode == "cpu-failure" ? nullptr : &rec;
}
void SherpaOnnxDestroyOfflineRecognizer(const SherpaOnnxOfflineRecognizer *) {}
const SherpaOnnxOfflineStream *SherpaOnnxCreateOfflineStream(const SherpaOnnxOfflineRecognizer *) {
    static SherpaOnnxOfflineStream stream;
    return &stream;
}
void SherpaOnnxAcceptWaveformOffline(const SherpaOnnxOfflineStream *, int32_t, const float *, int32_t) {}
void SherpaOnnxDecodeOfflineStream(const SherpaOnnxOfflineRecognizer *, const SherpaOnnxOfflineStream *) {}
const SherpaOnnxOfflineRecognizerResult *SherpaOnnxGetOfflineStreamResult(const SherpaOnnxOfflineStream *) {
    static SherpaOnnxOfflineRecognizerResult result{};
    result.text = "CPU";
    return &result;
}
void SherpaOnnxDestroyOfflineRecognizerResult(const SherpaOnnxOfflineRecognizerResult *) {}
void SherpaOnnxDestroyOfflineStream(const SherpaOnnxOfflineStream *) {}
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
    stt::SttEngine engine;
    bool ok = engine.init(mode == "generic" ? cpu.string() : ar1.string(), "");
    if (ok && (mode == "transcribe" || mode == "cancel" || mode == "healthy")) {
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
    require(legacyStarts == (mode == "generic") && ar1Starts == (mode != "hotwords" && mode != "generic"));
    require(cpuStarts == (mode != "cancel" && mode != "healthy" && mode != "no-cpu"));
} catch (const std::exception &error) {
    std::cerr << error.what() << "\n";
    return 1;
}
