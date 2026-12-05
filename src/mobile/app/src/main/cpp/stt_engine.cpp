#include "stt_engine.h"
#if STT_HAVE_QWEN_AR1
#include "qwen3_ar1_backend.h"
#endif
#if STT_USE_QNN
#include "qwen3_qnn_backend.h"
#include "qwen3_tokenizer.h"
#endif
#if STT_USE_QNN
#include "firered_ctc_qnn_backend.h"
#include "fire_red_qnn_model_lib_backend.h"
#include "kaldi-native-fbank/csrc/online-feature.h"
#include "sherpa-onnx/csrc/math.h"
#endif
#if STT_USE_QNN && __has_include("QnnInterface.h") && __has_include("System/QnnSystemInterface.h")
#define STT_HAVE_SENSEVOICE_CONTEXT_PROBE 1
#include "qnn_common_helpers.h"
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#endif
#include <algorithm>
#include <cmath>
#include <limits>
#include <utility>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <thread>
#include <chrono>
#include <array>
#include <vector>
#ifndef STT_ENGINE_METADATA_ONLY
#include <android/log.h>
#include <unistd.h>
#endif

#ifndef STT_ENGINE_METADATA_ONLY
#define LOG_TAG "STT_Engine"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN, LOG_TAG, __VA_ARGS__)
#else
#define LOGI(...)
#define LOGE(...)
#endif

#ifndef STT_ENGINE_METADATA_ONLY
extern "C" {
#include "sherpa-onnx/c-api/c-api.h"
}
#endif

namespace stt {

namespace {

#if STT_USE_QNN
constexpr int kQwen3MelDim = 128;
constexpr int kQwen3MaxNewTokens = 128;
constexpr int kQwen3MaxTotalLen = 512;
constexpr int kQwen3ChunkSize = 100;
constexpr char kQwen3SystemPromptPrefix[] = "<|im_start|>system\n";
constexpr char kQwen3SystemPromptSuffix[] = "<|im_end|>\n<|im_start|>user\n<|audio_start|>";

static int featToAudioTokensLen(int featLen, int chunkSize) {
    if (featLen <= 0 || chunkSize <= 0) {
        return 0;
    }

    auto convOutLen3xStride2 = [](int n) -> int {
        int x = (n + 1) / 2;
        x = (x + 1) / 2;
        return (x + 1) / 2;
    };

    auto afterCnn = [](int x) -> int {
        if (x <= 0) {
            return 0;
        }
        x = (x - 1) / 2 + 1;
        x = (x - 1) / 2 + 1;
        return (x - 1) / 2 + 1;
    };

    const int cs = chunkSize;
    const int nChunks = (featLen + cs - 1) / cs;
    const int lastChunk = featLen - (nChunks - 1) * cs;
    return (nChunks - 1) * afterCnn(cs) + convOutLen3xStride2(lastChunk);
}

static std::vector<float> trimAudioFeaturesForDecoder(const std::vector<float>& audioFeatures,
                                                      int srcFrames,
                                                      int hiddenDim,
                                                      int keepFrames) {
    if (srcFrames <= 0 || hiddenDim <= 0 || keepFrames <= 0 || audioFeatures.empty()) {
        return {};
    }
    keepFrames = std::min(srcFrames, keepFrames);
    std::vector<float> trimmed(static_cast<size_t>(keepFrames) * hiddenDim, 0.0f);
    std::memcpy(trimmed.data(), audioFeatures.data(), trimmed.size() * sizeof(float));
    return trimmed;
}

static std::vector<float> extractQwen3WhisperFeatures(const float* samples, size_t numSamples, int* outFrames) {
    if (outFrames) {
        *outFrames = 0;
    }
    if (!samples || numSamples == 0) {
        return {};
    }

    knf::WhisperFeatureOptions whisperOpts;
    whisperOpts.frame_opts.samp_freq = 16000;
    whisperOpts.dim = kQwen3MelDim;
    knf::OnlineWhisperFbank whisperFbank(whisperOpts);
    whisperFbank.AcceptWaveform(16000.0f, samples, static_cast<int32_t>(numSamples));
    whisperFbank.InputFinished();

    const int numFrames = whisperFbank.NumFramesReady();
    if (numFrames < 2) {
        return {};
    }

    std::vector<float> features(static_cast<size_t>(numFrames) * kQwen3MelDim, 0.0f);
    float* dst = features.data();
    for (int i = 0; i < numFrames; ++i) {
        const float* frame = whisperFbank.GetFrame(i);
        std::copy(frame, frame + kQwen3MelDim, dst);
        dst += kQwen3MelDim;
    }

    sherpa_onnx::NormalizeWhisperFeatures(features.data(), numFrames, kQwen3MelDim);
    if (outFrames) {
        *outFrames = numFrames;
    }
    return features;
}

// FireRedASR2-CTC uses a standard 80-bin fbank (16 kHz, 25 ms / 10 ms),
// FireRedASR2-CTC frontend: kaldi fbank (80 bins, 16 kHz, 25/10 ms, povey
// window, low=20, high=0, snip_edges) computed on int16-range waveform
// (x32768) and then per-dim CMVN from the model metadata (cmvn_mean /
// cmvn_inv_stddev) — same as sherpa-onnx's OfflineFireRedAsrCtcModel.
struct FireRedFbankOpts {
    int32_t sample_rate = 16000;
    int32_t num_mel_bins = 80;
    float frame_length_ms = 25.0f;
    float frame_shift_ms = 10.0f;
    float low_freq = 20.0f;
    float high_freq = 0.0f;
    float dither = 0.0f;
};

static std::vector<float> extractFireRedFbank(const float* samples, size_t numSamples,
                                              int* outFrames, const FireRedFbankOpts& o = {}) {
    if (outFrames) *outFrames = 0;
    if (!samples || numSamples == 0) return {};

    knf::FbankOptions opts;
    opts.frame_opts.samp_freq = o.sample_rate;
    opts.frame_opts.frame_shift_ms = o.frame_shift_ms;
    opts.frame_opts.frame_length_ms = o.frame_length_ms;
    opts.frame_opts.dither = o.dither;
    opts.frame_opts.preemph_coeff = 0.97f;
    opts.frame_opts.remove_dc_offset = true;
    opts.frame_opts.window_type = "povey";
    opts.frame_opts.snip_edges = true;
    opts.mel_opts.num_bins = o.num_mel_bins;
    opts.mel_opts.low_freq = o.low_freq;
    opts.mel_opts.high_freq = o.high_freq;

    std::vector<float> scaled(numSamples);
    for (size_t i = 0; i < numSamples; ++i) {
        scaled[i] = samples[i] * 32768.0f;
    }

    knf::OnlineFbank fbank(opts);
    fbank.AcceptWaveform(static_cast<float>(o.sample_rate), scaled.data(),
                         static_cast<int32_t>(numSamples));
    fbank.InputFinished();
    const int numFrames = fbank.NumFramesReady();
    if (numFrames < 1) return {};

    std::vector<float> features(static_cast<size_t>(numFrames) * o.num_mel_bins, 0.0f);
    float* dst = features.data();
    for (int i = 0; i < numFrames; ++i) {
        const float* frame = fbank.GetFrame(i);
        std::copy(frame, frame + o.num_mel_bins, dst);
        dst += o.num_mel_bins;
    }
    if (outFrames) *outFrames = numFrames;
    return features;
}

static std::vector<int64_t> buildQwen3Prompt(
    const Qwen3Tokenizer& tokenizer,
    int audioTokenLen,
    const std::string& hotwords,
    const std::string& language,
    int* outBeforeLen = nullptr,
    int* outAudioTokenLen = nullptr) {
    std::vector<int64_t> prompt;

    const std::string beforeUtf8 =
        std::string(kQwen3SystemPromptPrefix) + hotwords + kQwen3SystemPromptSuffix;
    const auto beforeIds = tokenizer.encode(beforeUtf8);
    prompt.insert(prompt.end(), beforeIds.begin(), beforeIds.end());

    const int beforeLen = static_cast<int>(beforeIds.size());
    if (outBeforeLen) {
        *outBeforeLen = beforeLen;
    }

    const auto audioPadIds = tokenizer.encode("<|audio_pad|>");
    const int oneAudioLen = static_cast<int>(audioPadIds.size());
    for (int i = 0; i < audioTokenLen; ++i) {
        prompt.insert(prompt.end(), audioPadIds.begin(), audioPadIds.end());
    }

    auto afterIds = tokenizer.encode("<|audio_end|><|im_end|>\n<|im_start|>assistant\n");
    prompt.insert(prompt.end(), afterIds.begin(), afterIds.end());

    if (!language.empty()) {
        auto languageIds = tokenizer.encode("language " + language);
        prompt.insert(prompt.end(), languageIds.begin(), languageIds.end());
        const int asrTextTokenId = tokenizer.getTokenId("<asr_text>");
        if (asrTextTokenId >= 0) {
            prompt.push_back(asrTextTokenId);
        }
    }

    // max_total_len 裁剪：与 sherpa 对齐，当 prompt 超过限制时裁剪 audio_pad 数量
    int contextLen = static_cast<int>(prompt.size());
    if (contextLen > kQwen3MaxTotalLen && oneAudioLen > 0) {
        const int afterLen = contextLen - beforeLen - audioTokenLen * oneAudioLen;
        const int keepAudio = std::max(0, (kQwen3MaxTotalLen - beforeLen - std::max(0, afterLen)) / oneAudioLen);
        if (keepAudio < audioTokenLen) {
            LOGW("[DIAG-prompt] context_len=%d exceeds max_total_len=%d, truncating audio_pad: %d -> %d",
                 contextLen, kQwen3MaxTotalLen, audioTokenLen, keepAudio);
            // Rebuild prompt with fewer audio pads
            std::vector<int64_t> truncated;
            truncated.reserve(beforeLen + keepAudio * oneAudioLen + std::max(0, afterLen));
            truncated.insert(truncated.end(), prompt.begin(), prompt.begin() + beforeLen);
            for (int i = 0; i < keepAudio; ++i) {
                truncated.insert(truncated.end(), audioPadIds.begin(), audioPadIds.end());
            }
            truncated.insert(truncated.end(), prompt.end() - std::max(0, afterLen), prompt.end());
            prompt = std::move(truncated);
            audioTokenLen = keepAudio;
        }
    }

    if (outAudioTokenLen) {
        *outAudioTokenLen = audioTokenLen;
    }

    return prompt;
}

static void removeUtf8ReplacementChars(std::string* text) {
    if (!text || text->empty()) {
        return;
    }

    const std::string replacement = "\xEF\xBF\xBD";
    size_t pos = 0;
    while ((pos = text->find(replacement, pos)) != std::string::npos) {
        text->erase(pos, replacement.size());
    }
}

static bool isQwen3StopToken(const Qwen3Tokenizer& tokenizer, int tokenId) {
    const int eosId = tokenizer.getEosTokenId();
    if (eosId >= 0 && tokenId == eosId) {
        return true;
    }

    static constexpr const char* kStopTokens[] = {
        "<|im_end|>",
        "<|endoftext|>",
        "<|audio_start|>",
        "<|audio_end|>",
        "<|audio_pad|>",
        "<|im_start|>",
    };
    for (const char* token : kStopTokens) {
        const int id = tokenizer.getTokenId(token);
        if (id >= 0 && tokenId == id) {
            return true;
        }
    }

    return false;
}

static int argmaxFromLogitsAvoiding(const std::vector<float>& logits, int avoidId) {
    int bestId = 0;
    float bestValue = -std::numeric_limits<float>::infinity();
    bool found = false;

    for (size_t i = 0; i < logits.size(); ++i) {
        if (avoidId >= 0 && static_cast<int>(i) == avoidId) {
            continue;
        }
        const float value = logits[i];
        if (std::isfinite(value) && value > bestValue) {
            bestValue = value;
            bestId = static_cast<int>(i);
            found = true;
        }
    }

    return found ? bestId : 0;
}

static std::vector<int64_t> cleanQwen3GeneratedIds(
    const Qwen3Tokenizer& tokenizer,
    const std::vector<int64_t>& generatedIds) {
    std::vector<int64_t> cleaned = generatedIds;
    if (generatedIds.empty()) {
        return cleaned;
    }

    const int asrTextTokenId = tokenizer.getTokenId("<asr_text>");
    if (asrTextTokenId < 0) {
        return cleaned;
    }

    const size_t prefixWindow = std::min<size_t>(16, generatedIds.size());
    auto asrTextIt = std::find(
        generatedIds.begin(),
        generatedIds.begin() + static_cast<std::ptrdiff_t>(prefixWindow),
        static_cast<int64_t>(asrTextTokenId));
    if (asrTextIt == generatedIds.begin() ||
        asrTextIt == generatedIds.begin() + static_cast<std::ptrdiff_t>(prefixWindow)) {
        return cleaned;
    }

    std::vector<int64_t> prefixIds(generatedIds.begin(), std::next(asrTextIt));
    const std::string prefixText = tokenizer.decode(prefixIds);
    if (prefixText.rfind("language ", 0) == 0 &&
        prefixText.size() >= 10 &&
        prefixText.compare(prefixText.size() - 10, 10, "<asr_text>") == 0) {
        cleaned.assign(std::next(asrTextIt), generatedIds.end());
    }

    return cleaned;
}

static std::expected<std::string, RecognitionError> generateQwen3Text(
    Qwen3QnnBackend& backend,
    Qwen3Tokenizer& tokenizer,
    const std::vector<int64_t>& promptIds,
    const std::vector<float>& audioFeatures
#if STT_QWEN_STARTUP_PROBES
    , std::vector<int>* generatedTokenIds
#endif
) {
    if (promptIds.empty()) {
        return std::unexpected(RecognitionError::BackendFailure);
    }

    const int contextLen = static_cast<int>(promptIds.size());
    const int maxSeqLen = kQwen3MaxTotalLen;

    std::vector<float> logits(151936, 0.0f);
    std::vector<int64_t> localGenerated;
    localGenerated.reserve(kQwen3MaxNewTokens);

#if STT_QWEN_STARTUP_PROBES
    // [DIAG-prompt] Log prompt tokens
    LOGI("[DIAG-prompt] prompt length: %d tokens (max_total_len=%d)", contextLen, maxSeqLen);
    for (size_t i = 0; i < std::min<size_t>(20, promptIds.size()); ++i) {
        LOGI("[DIAG-prompt] token[%zu] = %lld", i, static_cast<long long>(promptIds[i]));
    }
    if (promptIds.size() > 20) {
        LOGI("[DIAG-prompt] ... (%zu more tokens)", promptIds.size() - 20);
    }

#else
    // Log only the prompt size, not its tokens.
    LOGI("[DIAG-prompt] prompt length: %d tokens (max_total_len=%d)", contextLen, maxSeqLen);
#endif
    // Prompt prefill: token-by-token (required by W=4 fixed-window decoder)
    int currentToken = static_cast<int>(promptIds.front());
    for (size_t i = 1; i < promptIds.size(); ++i) {
        if (!backend.decodeStep(currentToken, audioFeatures.data(), audioFeatures.size(), logits.data())) {
            LOGE("Qwen3 prompt prefill failed at token index %zu", i - 1);
            return std::unexpected(RecognitionError::BackendFailure);
        }
        currentToken = static_cast<int>(promptIds[i]);
    }

#if STT_QWEN_STARTUP_PROBES
    const int endOfTextId = tokenizer.getTokenId("<|endoftext|>");
    const int imEndId = tokenizer.getTokenId("<|im_end|>");
    LOGI("[DIAG-gen] stop ids: eos=%d im_end=%d endoftext=%d",
         tokenizer.getEosTokenId(), imEndId, endOfTextId);

#endif
    int curLen = contextLen;

    for (int step = 0; step < kQwen3MaxNewTokens; ++step) {
        // sherpa-aligned: check total sequence length limit
        if (curLen >= maxSeqLen) {
            LOGI("[DIAG-gen] reached max_total_len=%d at step=%d, stopping", maxSeqLen, step);
            break;
        }

        if (step + 1 == kQwen3MaxNewTokens) {
            LOGW("[DIAG-gen] result truncated, max_new_tokens=%d reached", kQwen3MaxNewTokens);
        }

        if (!backend.decodeStep(currentToken, audioFeatures.data(), audioFeatures.size(), logits.data())) {
            LOGE("Qwen3 generation failed at step %d", step);
            return std::unexpected(RecognitionError::BackendFailure);
        }

        const int nextId = backend.getLastArgmax();
        int selectedId = nextId;
        const int eosId = tokenizer.getEosTokenId();
        if (step == 0 && eosId >= 0 && selectedId == eosId) {
            selectedId = argmaxFromLogitsAvoiding(logits, eosId);
#if STT_QWEN_STARTUP_PROBES
            LOGI("[DIAG-gen] first token was eos=%d, retry selected=%d", eosId, selectedId);
#else
            LOGI("[DIAG-gen] first token was EOS, retried");
#endif
        }

#if STT_QWEN_STARTUP_PROBES
        if (step < 20) {
            LOGI("[DIAG-gen] step=%d, input=%d, argmax=%d, selected=%d, logits_sum=%.2f",
                 step, currentToken, nextId, selectedId, backend.getLastLogitsSum());
        }

#endif
        if (isQwen3StopToken(tokenizer, selectedId)) {
#if STT_QWEN_STARTUP_PROBES
            LOGI("[DIAG-gen] stop at step=%d token=%d", step, selectedId);
#else
            LOGI("[DIAG-gen] stop at step=%d", step);
#endif
            break;
        }

        localGenerated.push_back(selectedId);
        currentToken = selectedId;
        ++curLen;
    }

#if STT_QWEN_STARTUP_PROBES
    if (generatedTokenIds) {
        generatedTokenIds->clear();
        generatedTokenIds->reserve(localGenerated.size());
        for (int64_t id : localGenerated) {
            generatedTokenIds->push_back(static_cast<int>(id));
        }
    }

#endif
    const std::vector<int64_t> cleanedIds = cleanQwen3GeneratedIds(tokenizer, localGenerated);
    std::string text = tokenizer.decode(cleanedIds);
    removeUtf8ReplacementChars(&text);
    LOGI("[DIAG-gen] generated=%zu cleaned=%zu text_len=%zu stop_reason=%s",
         localGenerated.size(), cleanedIds.size(), text.size(),
         curLen >= maxSeqLen ? "max_total_len" :
         (localGenerated.size() >= static_cast<size_t>(kQwen3MaxNewTokens) ? "max_new_tokens" : "stop_token"));
    return text;
}
#endif

}  // namespace

static std::string stripSenseVoiceToken(std::string value) {
    if (value.rfind("<|", 0) == 0 && value.size() > 4 && value.substr(value.size() - 2) == "|>") {
        return value.substr(2, value.size() - 4);
    }
    return value;
}

static std::string jsonStringValue(const std::string& json, const std::string& key) {
    const std::string needle = "\"" + key + "\"";
    size_t pos = json.find(needle);
    if (pos == std::string::npos) return "";
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return "";
    pos = json.find('"', pos + 1);
    if (pos == std::string::npos) return "";
    size_t end = json.find('"', pos + 1);
    if (end == std::string::npos) return "";
    return json.substr(pos + 1, end - pos - 1);
}

SenseVoiceMetadata parseSenseVoiceMetadata(const std::string& json) {
    SenseVoiceMetadata metadata;
    std::string emotion = stripSenseVoiceToken(jsonStringValue(json, "emotion"));
    std::string event = stripSenseVoiceToken(jsonStringValue(json, "event"));
    if (!emotion.empty()) metadata.emotion = emotion;
    if (!event.empty()) metadata.event = event;
    return metadata;
}

#ifndef STT_ENGINE_METADATA_ONLY

struct SttEngine::Impl {
#if STT_HAVE_QWEN_AR1
    std::unique_ptr<Qwen3Ar1Backend> qwenAr1;
    std::string qwenAr1CpuModelDir;
    bool reuseAr1CpuFallback = false;
    std::unique_ptr<SttEngine> ar1CpuFallback;
    int ar1CpuThreads = 0;
    std::string ar1CpuHotwords;
#endif
    const SherpaOnnxOnlineRecognizer* recognizer = nullptr;
    const SherpaOnnxOfflineRecognizer* offlineRecognizer = nullptr;
    ~Impl() {
        if (recognizer) SherpaOnnxDestroyOnlineRecognizer(recognizer);
        if (offlineRecognizer) SherpaOnnxDestroyOfflineRecognizer(offlineRecognizer);
    }
#if STT_USE_QNN
    std::unique_ptr<Qwen3QnnBackend> qwen3QnnBackend;
    std::unique_ptr<Qwen3Tokenizer> qwen3Tokenizer;
    std::unique_ptr<FireRedCtcQnnBackend> fireRedCtcQnn;
    std::unique_ptr<FireRedQnnModelLibBackend> fireRedModelLib;
#endif
};

static bool fileExists(const std::string& path) {
    return SherpaOnnxFileExists(path.c_str());
}

#if STT_HAVE_SENSEVOICE_CONTEXT_PROBE
static bool senseVoiceContextReadable(const std::string& path, const std::string& systemLibrary) {
    const int fd = open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) return false;
    struct stat file {};
    size_t bytes = 0;
    void* buffer = MAP_FAILED;
    if (fstat(fd, &file) == 0 && S_ISREG(file.st_mode) && file.st_size > 0
        && static_cast<uintmax_t>(file.st_size) <= std::numeric_limits<size_t>::max()) {
        bytes = static_cast<size_t>(file.st_size);
        buffer = mmap(nullptr, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE, fd, 0);
    }
    close(fd);
    if (buffer == MAP_FAILED) return false;
    const auto unmap = [bytes](void* data) { munmap(data, bytes); };
    const std::unique_ptr<void, decltype(unmap)> mapped(buffer, unmap);

    void* library = nullptr;
    QNN_SYSTEM_INTERFACE_VER_TYPE api{};
    if (!qnn::loadSystem(std::filesystem::path(systemLibrary).parent_path().string(), library, api)) return false;
    const auto closeLibrary = [](void* handle) { dlclose(handle); };
    const std::unique_ptr<void, decltype(closeLibrary)> system(library, closeLibrary);
    if (!api.systemContextCreate || !api.systemContextGetBinaryInfo || !api.systemContextFree) return false;

    QnnSystemContext_Handle_t context = nullptr;
    if (api.systemContextCreate(&context) != QNN_SUCCESS || !context) return false;
    const QnnSystemContext_BinaryInfo_t* info = nullptr;
    Qnn_ContextBinarySize_t infoSize = 0;
    const auto status = api.systemContextGetBinaryInfo(context, mapped.get(), bytes, &info, &infoSize);
    const bool readable = status == QNN_SUCCESS && info;
    api.systemContextFree(context);
    if (!readable) LOGW("SenseVoice QNN context metadata failed validation (%d)", static_cast<int>(status));
    return readable;
}
#endif

static int readPositiveIntFile(const std::string& path) {
    std::ifstream is(path, std::ios::binary);
    if (!is) return 0;
    int value = 0;
    is >> value;
    return value > 0 ? value : 0;
}

static std::string readTextFile(const std::string& path, size_t maximumBytes) {
    std::error_code error;
    if (!std::filesystem::is_regular_file(path, error)) return {};
    std::ifstream is(path, std::ios::binary);
    if (!is) return {};
    std::string value(maximumBytes + 1, '\0');
    is.read(value.data(), static_cast<std::streamsize>(value.size()));
    const auto size = static_cast<size_t>(is.gcount());
    if (is.bad() || size > maximumBytes) {
        LOGW("Ignoring unreadable or oversized text configuration");
        return {};
    }
    value.resize(size);
    if (value.find('\0') != std::string::npos) {
        LOGW("Ignoring text configuration with a NUL byte");
        return {};
    }
    while (!value.empty() && (value.back() == '\n' || value.back() == '\r' || value.back() == ' ' || value.back() == '\t')) {
        value.pop_back();
    }
    return value;
}

#if STT_USE_QNN
static std::string readQwen3Hotwords(const std::string& modelDir) {
    constexpr size_t maxHotwordsBytes = 4096;
    return readTextFile(modelDir + "/qwen3_hotwords.txt", maxHotwordsBytes);
}
#endif

static bool endsWith(const std::string& value, const std::string& suffix) {
    return value.size() >= suffix.size() &&
           value.compare(value.size() - suffix.size(), suffix.size(), suffix) == 0;
}

static int readQnnVtcmMb(const std::string& modelDir) {
    int fileValue = readPositiveIntFile(modelDir + "/qnn_vtcm_mb.txt");
    if (fileValue > 0) return fileValue;
    const char* raw = std::getenv("STT_QNN_VTCM_MB");
    if (!raw || !*raw) return 8;
    int value = std::atoi(raw);
    if (value <= 0) return 8;
    return value;
}

static int readQnnSocId(const std::string& modelDir) {
    // QNN_SOC_MODEL_* value from QnnTypes.h (SM8735 = 85, SM8750 = 69, SM8550 = 43).
    int fileValue = readPositiveIntFile(modelDir + "/qnn_soc_id.txt");
    if (fileValue > 0) return fileValue;
    const char* raw = std::getenv("STT_QNN_SOC_ID");
    if (!raw || !*raw) return 85;
    int value = std::atoi(raw);
    if (value <= 0) return 85;
    return value;
}

static std::string readQnnDspArch(const std::string& modelDir) {
    // Must match the device HTP arch (SM8735 -> v73, SM8750 -> v79, SM8550 -> v73).
    std::string fileValue = readTextFile(modelDir + "/qnn_dsp_arch.txt", 64);
    if (!fileValue.empty()) return fileValue;
    const char* raw = std::getenv("STT_QNN_DSP_ARCH");
    if (raw && *raw) return std::string(raw);
    return "v73";
}

static int clampCpuFallbackThreads(int value) {
    if (value < 2) return 2;
    if (value > 4) return 4;
    return value;
}

static int readCpuFallbackThreads(const std::string& modelDir) {
    int fileValue = readPositiveIntFile(modelDir + "/cpu_threads.txt");
    if (fileValue > 0) return clampCpuFallbackThreads(fileValue);
    const char* raw = std::getenv("STT_CPU_FALLBACK_THREADS");
    if (!raw || !*raw) return 2;
    int value = std::atoi(raw);
    if (value <= 0) return 2;
    return clampCpuFallbackThreads(value);
}

static long readRssKb() {
    std::ifstream is("/proc/self/statm");
    if (!is) return 0;

    long sizePages = 0;
    long residentPages = 0;
    is >> sizePages >> residentPages;
    if (residentPages <= 0) return 0;

    const long pageSize = static_cast<long>(sysconf(_SC_PAGESIZE));
    if (pageSize <= 0) return 0;

    return residentPages * (pageSize / 1024);
}

static bool writeQnnHtpConfig(const std::string& path, const std::string& modelDir) {
    std::ofstream os(path, std::ios::binary | std::ios::trunc);
    if (!os) return false;

    int vtcmMb = readQnnVtcmMb(modelDir);
    int socId = readQnnSocId(modelDir);
    std::string dspArch = readQnnDspArch(modelDir);

    os <<
        "{\n"
        "  \"graphs\": [\n"
        "    {\n"
        "      \"vtcm_mb\": " << vtcmMb << ",\n"
        "      \"O\": 3,\n"
        "      \"graph_names\": [\"model\"]\n"
        "    }\n"
        "  ],\n"
        "  \"devices\": [\n"
        "    {\n"
        "      \"device_id\": 0,\n"
        "      \"soc_id\": " << socId << ",\n"
        "      \"dsp_arch\": \"" << dspArch << "\",\n"
        "      \"cores\": [\n"
        "        {\n"
        "          \"core_id\": 0,\n"
        "          \"perf_profile\": \"burst\",\n"
        "          \"rpc_control_latency\": 200\n"
        "        }\n"
        "      ]\n"
        "    }\n"
        "  ]\n"
        "}\n";
    return os.good();
}

SttEngine::SttEngine() = default;
SttEngine::~SttEngine() = default;

#if STT_USE_QNN
bool SttEngine::initQwen3Cpu(const std::string& qwen3CpuModelDir) {
    return initQwen3Cpu(qwen3CpuModelDir, readCpuFallbackThreads(qwen3CpuModelDir),
                       readQwen3Hotwords(qwen3CpuModelDir));
}

bool SttEngine::initQwen3Cpu(const std::string& qwen3CpuModelDir, int cpuFallbackThreads,
                            const std::string& hotwords) {
    m_initialized = false;
    m_impl = std::make_unique<Impl>();
    m_backendType = BackendType::Qwen3AsrCpu;
    m_backendName = "qwen3_asr_cpu";

    const auto qwen3CpuConvFrontendPath = qwen3CpuModelDir + "/conv_frontend.onnx";
    const auto qwen3CpuEncoderPath = qwen3CpuModelDir + "/encoder.int8.onnx";
    const auto qwen3CpuDecoderPath = qwen3CpuModelDir + "/decoder.int8.onnx";
    const auto qwen3CpuTokenizerPath = qwen3CpuModelDir + "/tokenizer";

    SherpaOnnxOfflineRecognizerConfig config;
    memset(&config, 0, sizeof(config));
    config.feat_config.sample_rate = 16000;
    config.feat_config.feature_dim = 128;
    config.model_config.qwen3_asr.conv_frontend = qwen3CpuConvFrontendPath.c_str();
    config.model_config.qwen3_asr.encoder = qwen3CpuEncoderPath.c_str();
    config.model_config.qwen3_asr.decoder = qwen3CpuDecoderPath.c_str();
    config.model_config.qwen3_asr.tokenizer = qwen3CpuTokenizerPath.c_str();
    config.model_config.qwen3_asr.max_total_len = 512;
    config.model_config.qwen3_asr.max_new_tokens = 128;
    config.model_config.qwen3_asr.temperature = 0.000001f;
    config.model_config.qwen3_asr.top_p = 0.8f;
    config.model_config.qwen3_asr.seed = 42;
    config.model_config.qwen3_asr.hotwords = hotwords.empty() ? nullptr : hotwords.c_str();
    config.model_config.num_threads = cpuFallbackThreads;
    config.model_config.provider = "cpu";
    config.model_config.debug = 0;
    config.decoding_method = "greedy_search";

    LOGI("Selected backend: %s", m_backendName.c_str());
    LOGI("CPU fallback threads: %d", cpuFallbackThreads);
    LOGI("Qwen3 hotwords: %s", hotwords.empty() ? "empty" : "configured");
    LOGI("Creating offline Qwen3-ASR recognizer...");

    __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D1", "backend=%s", m_backendName.c_str());
    __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D1", "init_start");
    const auto initStart = std::chrono::steady_clock::now();
    m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
    const auto initEnd = std::chrono::steady_clock::now();
    const long initMs = static_cast<long>(
        std::chrono::duration_cast<std::chrono::milliseconds>(initEnd - initStart).count());
    const long initRssKb = readRssKb();

    if (!m_impl->offlineRecognizer) {
        __android_log_print(ANDROID_LOG_ERROR, "STT_GATE_D1",
            "init_failed init_ms=%ld rss_kb=%ld", initMs, initRssKb);
        LOGE("Failed to create offline Qwen3-ASR recognizer");
        return false;
    }

    __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D1",
        "init_done init_ms=%ld rss_kb=%ld", initMs, initRssKb);
    m_initialized = true;
    LOGI("Initialized OK, backend=%s", m_backendName.c_str());
    return true;
}

#if STT_HAVE_QWEN_AR1
std::expected<void, RecognitionError> SttEngine::cacheAr1CpuFallback(int threads, std::string hotwords,
                                                                    const std::atomic<bool>* keepRunning) {
    auto fallback = std::make_unique<SttEngine>();
    if (!fallback->initQwen3Cpu(m_impl->qwenAr1CpuModelDir, threads, hotwords)) {
        return std::unexpected(RecognitionError::BackendFailure);
    }
    if (keepRunning && !keepRunning->load()) return std::unexpected(RecognitionError::Cancelled);
    m_impl->ar1CpuFallback = std::move(fallback);
    m_impl->ar1CpuThreads = threads;
    m_impl->ar1CpuHotwords = std::move(hotwords);
    return {};
}
#endif
#endif

bool SttEngine::initFireRedCpu(const std::string& modelDir) {
    const auto model = modelDir + "/model.int8.onnx";
    const auto tokens = modelDir + "/tokens.txt";
    if (!fileExists(model) || !fileExists(tokens)) return false;
    m_backendType = BackendType::FireRedAsr2Ctc;
    m_backendName = "fire_red_asr2_ctc";

    const int cpuFallbackThreads = readCpuFallbackThreads(modelDir);

    SherpaOnnxOfflineRecognizerConfig config;
    memset(&config, 0, sizeof(config));
    config.feat_config.sample_rate = 16000;
    config.feat_config.feature_dim = 80;
    config.model_config.fire_red_asr_ctc.model = model.c_str();
    config.model_config.tokens = tokens.c_str();
    config.model_config.num_threads = cpuFallbackThreads;
    config.model_config.provider = "cpu";
    config.model_config.debug = 0;
    config.decoding_method = "greedy_search";

    LOGI("Selected backend: %s", m_backendName.c_str());
    LOGI("FireRedASR2-CTC model: %s", model.c_str());
    LOGI("CPU fallback threads: %d", cpuFallbackThreads);
    LOGI("Creating offline FireRedASR2-CTC recognizer...");
    m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
    if (!m_impl->offlineRecognizer) {
        LOGE("Failed to create offline FireRedASR2-CTC recognizer");
        return false;
    }
    m_initialized = true;
    LOGI("Initialized OK, backend=%s", m_backendName.c_str());
    return true;
}

bool SttEngine::init(const std::string& modelDir, const std::string& qnnLibDir, bool fireRedCpuOnly) {
    // Reinitialization releases all handles from the previous model or failed attempt.
    m_initialized = false;
    m_backendType = BackendType::Unknown;
    m_backendName = "unknown";
    m_impl = std::make_unique<Impl>();
    if (fireRedCpuOnly) return initFireRedCpu(modelDir);
#if STT_HAVE_QWEN_AR1
    if (fileExists(modelDir + "/qwen3_ar1.txt")) {
        const auto cpuDir = (std::filesystem::path(modelDir).parent_path() /
                             "qwen3-asr-0.6b").string();
        const bool hasCpuFallback = !fileExists(cpuDir + "/qwen3_ar1.txt") &&
            fileExists(cpuDir + "/conv_frontend.onnx") && fileExists(cpuDir + "/encoder.int8.onnx") &&
            fileExists(cpuDir + "/decoder.int8.onnx") && fileExists(cpuDir + "/tokenizer/vocab.json");
        const auto hotwords = hasCpuFallback ? readQwen3Hotwords(cpuDir) : std::string{};
        if (!hotwords.empty()) {
            LOGI("Using Qwen3 CPU backend for configured hotwords");
            return initQwen3Cpu(cpuDir, readCpuFallbackThreads(cpuDir), hotwords);
        }
        auto tokenizer = std::make_unique<Qwen3Tokenizer>();
        auto backend = std::make_unique<Qwen3Ar1Backend>();
        if (tokenizer->load(modelDir + "/tokenizer") && tokenizer->getTokenId("<asr_text>") == 151704 &&
            backend->init(modelDir, qnnLibDir)) {
            m_impl->qwen3Tokenizer = std::move(tokenizer);
            m_impl->qwenAr1 = std::move(backend);
            if (hasCpuFallback) {
                m_impl->qwenAr1CpuModelDir = cpuDir;
#if STT_QWEN_CPU_CACHE_TRIAL
                m_impl->reuseAr1CpuFallback = fileExists(modelDir + "/ar1-cache-cpu-fallback.txt");
                if (m_impl->reuseAr1CpuFallback && fileExists(modelDir + "/ar1-prewarm-cpu-fallback.txt")) {
                    if (cacheAr1CpuFallback(readCpuFallbackThreads(cpuDir), {}, nullptr)) {
                        LOGI("AR1 startup CPU prewarm ready");
                    } else {
                        LOGW("AR1 startup CPU prewarm failed; CPU fallback remains lazy");
                    }
                }
#endif
            }
            m_backendType = BackendType::Qwen3Ar1Qnn;
            m_backendName = "qwen3_asr_ar1_qnn";
            m_initialized = true;
            LOGI("Initialized OK, backend=%s", m_backendName.c_str());
            return true;
        }
        LOGW("Qwen3 AR1 initialization failed");
        if (hasCpuFallback) return initQwen3Cpu(cpuDir);
        return false;
    }
#endif
    std::string senseVoiceQnnPath = modelDir + "/model.bin";
    std::string senseVoiceQnnLibPath = modelDir + "/libmodel.so";
    std::string packagedSenseVoiceQnnLibPath = qnnLibDir.empty() ? "libmodel.so" : (qnnLibDir + "/libmodel.so");
    std::string zipformerPath = modelDir + "/model.int8.onnx";
    std::string bbpePath = modelDir + "/bbpe.model";
    std::string tokensPath = modelDir + "/tokens.txt";
    std::string encoderPath = modelDir + "/encoder.int8.onnx";
    std::string decoderPath = modelDir + "/decoder.int8.onnx";
    std::string qwen3ConvFrontendPath = modelDir + "/conv_frontend.onnx";
    std::string qwen3TokenizerPath = modelDir + "/tokenizer";
    std::string qwen3HotwordsPath = modelDir + "/qwen3_hotwords.txt";
    
    std::string qwen3CpuModelDir = modelDir;
    if (endsWith(modelDir, "-qnn")) {
        qwen3CpuModelDir = modelDir.substr(0, modelDir.size() - 4);
    }

    std::string qwen3QnnModelDir = endsWith(modelDir, "-qnn") ? modelDir : (modelDir + "-qnn");
    // Prefer decoder-w128 if present, fallback to decoder-w4
    std::string qwen3QnnDecoderDir = qwen3QnnModelDir + "/decoder-w128";
    std::string qwen3QnnDecoderLibPath = qwen3QnnDecoderDir + "/libmodel.so";
    if (!fileExists(qwen3QnnDecoderLibPath)) {
        qwen3QnnDecoderDir = qwen3QnnModelDir + "/decoder-w4";
        qwen3QnnDecoderLibPath = qwen3QnnDecoderDir + "/libmodel.so";
    }
    LOGI("  QNN decoder window: %s", qwen3QnnDecoderDir.c_str());
    std::string qwen3QnnRuntimeDecoderLibPath = qnnLibDir.empty() ? "" : (qnnLibDir + "/libmodel.so");
    std::string qwen3QnnConvFrontendPath = qwen3QnnModelDir + "/conv_frontend/libmodel.so";
    std::string qwen3QnnEncoderPath = qwen3QnnModelDir + "/encoder/libmodel.so";
    std::string qwen3QnnTokenizerPath = qwen3QnnModelDir + "/tokenizer";
    std::string qwen3CpuConvFrontendPath = qwen3CpuModelDir + "/conv_frontend.onnx";
    std::string qwen3CpuEncoderPath = qwen3CpuModelDir + "/encoder.int8.onnx";
    std::string qwen3CpuDecoderPath = qwen3CpuModelDir + "/decoder.int8.onnx";
    std::string qwen3CpuTokenizerPath = qwen3CpuModelDir + "/tokenizer";
    
    LOGI("Check files...");
    LOGI("  model dir: %s", modelDir.c_str());
    LOGI("  sensevoice qnn model.bin: %s", fileExists(senseVoiceQnnPath) ? "exists" : "MISSING");
    LOGI("  sensevoice qnn libmodel.so: %s", fileExists(senseVoiceQnnLibPath) ? "exists" : "MISSING");
    LOGI("  zipformer model.int8.onnx: %s", fileExists(zipformerPath) ? "exists" : "MISSING");
    LOGI("  zipformer bbpe.model: %s", fileExists(bbpePath) ? "exists" : "MISSING");
    LOGI("  tokens.txt: %s", fileExists(tokensPath) ? "exists" : "MISSING");
    LOGI("  paraformer encoder.int8.onnx: %s", fileExists(encoderPath) ? "exists" : "MISSING");
    LOGI("  paraformer decoder.int8.onnx: %s", fileExists(decoderPath) ? "exists" : "MISSING");
    LOGI("  qwen3 conv_frontend.onnx: %s", fileExists(qwen3ConvFrontendPath) ? "exists" : "MISSING");
    LOGI("  qwen3 tokenizer: %s", fileExists(qwen3TokenizerPath) ? "exists" : "MISSING");
    LOGI("  qwen3 qnn model dir: %s", fileExists(qwen3QnnModelDir) ? "exists" : "MISSING");
    LOGI("  qwen3 qnn decoder lib: %s", fileExists(qwen3QnnDecoderLibPath) ? "exists" : "MISSING");
    LOGI("  qwen3 qnn runtime decoder lib: %s", (!qwen3QnnRuntimeDecoderLibPath.empty() && fileExists(qwen3QnnRuntimeDecoderLibPath)) ? "exists" : "MISSING");
    LOGI("  qwen3 cpu model dir: %s", qwen3CpuModelDir.c_str());
    LOGI("  paraformer qnn libencoder.so: %s", fileExists(modelDir + "/libencoder.so") ? "exists" : "MISSING");
    LOGI("  paraformer qnn libpredictor.so: %s", fileExists(modelDir + "/libpredictor.so") ? "exists" : "MISSING");
    LOGI("  paraformer qnn libdecoder.so: %s", fileExists(modelDir + "/libdecoder.so") ? "exists" : "MISSING");

    bool isZipformerDir = modelDir.find("zipformer") != std::string::npos;
    bool hasSenseVoiceContext = fileExists(senseVoiceQnnPath);
    bool hasSenseVoiceLib = fileExists(senseVoiceQnnLibPath);
    bool useSenseVoiceQnn = !isZipformerDir && (hasSenseVoiceContext || hasSenseVoiceLib) && fileExists(tokensPath);
    bool useZipformer = fileExists(zipformerPath) && fileExists(tokensPath) && fileExists(bbpePath);
    // Zipformer-CTC QNN: single libmodel.so + tokens.txt (official asr-models-qnn package)
    std::string zipformerQnnLib = modelDir + "/libmodel.so";
    bool useZipformerCtcQnn = isZipformerDir && fileExists(zipformerQnnLib) && fileExists(tokensPath);
    bool useParaformer = fileExists(encoderPath) && fileExists(decoderPath) && fileExists(tokensPath);
    bool useQwen3Asr = fileExists(qwen3CpuConvFrontendPath) && fileExists(qwen3CpuEncoderPath) && fileExists(qwen3CpuDecoderPath) && fileExists(qwen3CpuTokenizerPath);
    bool useQwen3AsrQnn = (fileExists(qwen3QnnDecoderLibPath) || (!qwen3QnnRuntimeDecoderLibPath.empty() && fileExists(qwen3QnnRuntimeDecoderLibPath))) &&
        fileExists(qwen3QnnConvFrontendPath) && fileExists(qwen3QnnEncoderPath) && fileExists(qwen3QnnTokenizerPath);

    // Paraformer QNN: detect libencoder.so + libpredictor.so + libdecoder.so + tokens.txt
    std::string paraformerQnnEncoderLib = modelDir + "/libencoder.so";
    std::string paraformerQnnPredictorLib = modelDir + "/libpredictor.so";
    std::string paraformerQnnDecoderLib = modelDir + "/libdecoder.so";
    bool useParaformerQnn = fileExists(paraformerQnnEncoderLib)
        && fileExists(paraformerQnnPredictorLib)
        && fileExists(paraformerQnnDecoderLib)
        && fileExists(tokensPath);

    // Paraformer XNNPACK: offline Paraformer with XNNPACK EP
    std::string paraformerOfflineModelInt8 = modelDir + "/model.int8.onnx";
    std::string paraformerOfflineModelFp32 = modelDir + "/model.onnx";
    std::string paraformerOfflineModel;
    if (fileExists(paraformerOfflineModelInt8)) {
        paraformerOfflineModel = paraformerOfflineModelInt8;
    } else if (fileExists(paraformerOfflineModelFp32)) {
        paraformerOfflineModel = paraformerOfflineModelFp32;
    }
    // FireRedASR2-CTC packs ship the same model.int8.onnx / model.onnx names as
    // Paraformer XNNPACK; the directory-name gate keeps them apart. Without it
    // the paraformer branch would steal fire-red-asr2-ctc directories.
    bool isFireRedDir = modelDir.find("fire-red-asr2-ctc") != std::string::npos;
    bool isSenseVoiceDir = modelDir.find("sense-voice") != std::string::npos;
    bool useSenseVoiceCpu = isSenseVoiceDir && !paraformerOfflineModel.empty() && fileExists(tokensPath);
    bool useParaformerXnnpack = !isFireRedDir && !isSenseVoiceDir && !isZipformerDir && !useZipformer
        && !paraformerOfflineModel.empty() && fileExists(tokensPath);

    // FireRedASR2-CTC: offline CTC model (encoder + CTC branch only, non-autoregressive).
    // Detected by directory name + model.int8.onnx + tokens.txt. The directory-name gate
    // disambiguates it from the Paraformer XNNPACK pack which ships the same file names.
    std::string fireRedAsr2CtcModel = modelDir + "/model.int8.onnx";
    bool useFireRedAsr2Ctc = (modelDir.find("fire-red-asr2-ctc") != std::string::npos
        || modelDir.find("fire_red_qnn_ml") != std::string::npos)
        && fileExists(fireRedAsr2CtcModel) && fileExists(tokensPath);

    // FireRedASR2-CTC via ORT QNN EP: same model family but served by the
    // QDQ uint8 model (model.onnx) through the ORT QNN Execution Provider.
    // Uses the same directory; model.onnx takes priority over model.int8.onnx.
    std::string fireRedQnnModel = modelDir + "/model.onnx";
    std::string fireRedModelLib = modelDir + "/libmodel.so";
    bool useFireRedAsr2CtcQnn = (modelDir.find("fire-red-asr2-ctc") != std::string::npos
        || modelDir.find("fire_red_qnn_ml") != std::string::npos)
        && fileExists(tokensPath)
        && (fileExists(fireRedQnnModel) || fileExists(fireRedModelLib));


#if STT_USE_QNN
    if (useFireRedAsr2CtcQnn) {
        m_backendType = BackendType::FireRedAsr2CtcQnn;
        m_backendName = "fire_red_asr2_ctc_qnn";
        LOGI("Selected backend: %s", m_backendName.c_str());
        LOGI("FireRed QNN model: %s", fireRedQnnModel.c_str());

        // Prefer the QNN model-lib (context binary) backend when present:
        // it runs the staticized FireRed graph directly on HTP, bypassing the
        // ORT QNN EP op validation (which cannot accept Slice/Gather/Reshape
        // on int8 activations in the QAIRT 2.32 stack).
        const std::string fireRedModelLib = modelDir + "/libmodel.so";
        if (fileExists(fireRedModelLib)) {
            LOGI("FireRed QNN model-lib found: %s", fireRedModelLib.c_str());
            m_impl->fireRedModelLib = std::make_unique<FireRedQnnModelLibBackend>();
            if (!m_impl->fireRedModelLib->init(modelDir, qnnLibDir)) {
                LOGE("FireRed QNN model-lib init failed; falling back to ORT EP");
                m_impl->fireRedModelLib.reset();
            } else {
                m_backendName = m_impl->fireRedModelLib->backendName();
                m_initialized = true;
                LOGI("Initialized OK, backend=%s", m_backendName.c_str());
                return true;
            }
        } else {
            LOGI("FireRed QNN model-lib not present; using ORT QNN EP path");
        }

        m_impl->fireRedCtcQnn = std::make_unique<FireRedCtcQnnBackend>();
        if (!m_impl->fireRedCtcQnn->init(fireRedQnnModel, tokensPath, qnnLibDir, true)) {
            LOGE("FireRed QNN init failed");
            m_impl->fireRedCtcQnn.reset();
            return false;
        }
        // Adopt the effective backend name (qnn vs cpu fallback).
        m_backendName = m_impl->fireRedCtcQnn->backendName();
        m_initialized = true;
        LOGI("Initialized OK, backend=%s", m_backendName.c_str());
        return true;
    }

    if (useSenseVoiceQnn) {
        m_backendType = BackendType::SenseVoiceQnn;
        m_backendName = "sensevoice_qnn";

        std::string htpExtensionsLib = qnnLibDir.empty()
            ? "libQnnHtpNetRunExtensions.so"
            : (qnnLibDir + "/libQnnHtpNetRunExtensions.so");
        std::string qnnBackendLib = qnnLibDir.empty()
            ? "libQnnHtp.so"
            : (qnnLibDir + "/libQnnHtp.so");
        if (!fileExists(qnnBackendLib)) {
            qnnBackendLib = modelDir + "/libQnnHtp.so";
        }
        if (!fileExists(qnnBackendLib)) {
            qnnBackendLib = "libQnnHtp.so";
        }
        std::string qnnSystemLib = qnnLibDir.empty()
            ? "libQnnSystem.so"
            : (qnnLibDir + "/libQnnSystem.so");
        if (!fileExists(qnnSystemLib)) {
            qnnSystemLib = modelDir + "/libQnnSystem.so";
        }
        if (!fileExists(qnnSystemLib)) {
            qnnSystemLib = "libQnnSystem.so";
        }
#if STT_HAVE_SENSEVOICE_CONTEXT_PROBE
        // Sherpa can exit the process when loading invalid context metadata.
        // Validate the explicit context before starting that recognizer.
        if (hasSenseVoiceContext && !senseVoiceContextReadable(senseVoiceQnnPath, qnnSystemLib)) {
            LOGE("Cannot read SenseVoice QNN context metadata");
            return false;
        }
#endif
        std::string htpConfigPath = modelDir + "/htp_config.json";
        if (writeQnnHtpConfig(htpConfigPath, modelDir)) {
            setenv("SHERPA_ONNX_QNN_HTP_EXTENSIONS_LIB", htpExtensionsLib.c_str(), 1);
            setenv("SHERPA_ONNX_QNN_HTP_EXTENSIONS_CONFIG", htpConfigPath.c_str(), 1);
            unsetenv("SHERPA_ONNX_QNN_HTP_SIGNED_PD");
            LOGI("QNN HTP extensions lib: %s", htpExtensionsLib.c_str());
            LOGI("QNN HTP config: %s", htpConfigPath.c_str());
            LOGI("QNN HTP vtcm_mb: %d", readQnnVtcmMb(modelDir));
            LOGI("QNN HTP soc_id: %d, dsp_arch: %s", readQnnSocId(modelDir), readQnnDspArch(modelDir).c_str());
        } else {
            LOGE("Failed to write QNN HTP config: %s", htpConfigPath.c_str());
        }

        SherpaOnnxOfflineRecognizerConfig config;
        memset(&config, 0, sizeof(config));
        config.feat_config.sample_rate = 16000;
        config.feat_config.feature_dim = 80;
        if (fileExists(packagedSenseVoiceQnnLibPath)) {
            config.model_config.sense_voice.model = packagedSenseVoiceQnnLibPath.c_str();
        } else if (hasSenseVoiceLib) {
            config.model_config.sense_voice.model = senseVoiceQnnLibPath.c_str();
        }
        config.model_config.sense_voice.language = "auto";
        config.model_config.sense_voice.use_itn = 1;
#if defined(SHERPA_C_API_HAS_QNN_FIELDS)
        // Only present in sherpa-onnx builds that expose the QAIRT context
        // binary provider fields; the vendored v1.12.39 c-api does not.
        config.model_config.sense_voice.qnn_backend_lib = qnnBackendLib.c_str();
        // Context binary path: when the file does not exist yet, sherpa runs
        // InitFromModelLib (~14s graph build) and then saves a binary via
        // CreateContextBinary using the CURRENT QNN stack; later starts load
        // it directly (fast path). A binary generated by a different QNN
        // revision fails to deserialize ("graphs Info v3"), so delete the
        // file whenever the QNN runtime stack is swapped.
        config.model_config.sense_voice.qnn_context_binary = senseVoiceQnnPath.c_str();
        config.model_config.sense_voice.qnn_system_lib = qnnSystemLib.c_str();
#endif
        config.model_config.tokens = tokensPath.c_str();
        config.model_config.num_threads = 1;
        config.model_config.provider = "qnn";
        config.model_config.debug = 0;
        config.decoding_method = "greedy_search";

        LOGI("Selected backend: %s", m_backendName.c_str());
        LOGI("QNN model lib: %s", fileExists(packagedSenseVoiceQnnLibPath) ? packagedSenseVoiceQnnLibPath.c_str() : (hasSenseVoiceLib ? senseVoiceQnnLibPath.c_str() : "MISSING"));
        LOGI("QNN backend lib: %s", qnnBackendLib.c_str());
        LOGI("QNN system lib: %s", qnnSystemLib.c_str());
        LOGI("QNN context binary: %s", hasSenseVoiceContext ? senseVoiceQnnPath.c_str() : "not present; init from libmodel.so");
        LOGI("Creating offline QNN recognizer...");
        m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
        if (!m_impl->offlineRecognizer) {
            LOGE("Failed to create offline QNN recognizer");
            return false;
        }
        m_initialized = true;
        LOGI("Initialized OK, backend=%s", m_backendName.c_str());
        return true;
    }

    if (useZipformerCtcQnn) {
        m_backendType = BackendType::ZipformerCtcQnn;
        m_backendName = "zipformer_ctc_qnn";

        std::string htpExtensionsLib = qnnLibDir.empty()
            ? "libQnnHtpNetRunExtensions.so"
            : (qnnLibDir + "/libQnnHtpNetRunExtensions.so");
        std::string qnnBackendLib = qnnLibDir.empty()
            ? "libQnnHtp.so"
            : (qnnLibDir + "/libQnnHtp.so");
        if (!fileExists(qnnBackendLib)) {
            qnnBackendLib = modelDir + "/libQnnHtp.so";
        }
        if (!fileExists(qnnBackendLib)) {
            qnnBackendLib = "libQnnHtp.so";
        }
        std::string qnnSystemLib = qnnLibDir.empty()
            ? "libQnnSystem.so"
            : (qnnLibDir + "/libQnnSystem.so");
        if (!fileExists(qnnSystemLib)) {
            qnnSystemLib = modelDir + "/libQnnSystem.so";
        }
        if (!fileExists(qnnSystemLib)) {
            qnnSystemLib = "libQnnSystem.so";
        }
        std::string htpConfigPath = modelDir + "/htp_config.json";
        if (writeQnnHtpConfig(htpConfigPath, modelDir)) {
            setenv("SHERPA_ONNX_QNN_HTP_EXTENSIONS_LIB", htpExtensionsLib.c_str(), 1);
            setenv("SHERPA_ONNX_QNN_HTP_EXTENSIONS_CONFIG", htpConfigPath.c_str(), 1);
            unsetenv("SHERPA_ONNX_QNN_HTP_SIGNED_PD");
            LOGI("QNN HTP extensions lib: %s", htpExtensionsLib.c_str());
            LOGI("QNN HTP config: %s", htpConfigPath.c_str());
        } else {
            LOGE("Failed to write QNN HTP config: %s", htpConfigPath.c_str());
        }

        SherpaOnnxOfflineRecognizerConfig config;
        memset(&config, 0, sizeof(config));
        config.feat_config.sample_rate = 16000;
        config.feat_config.feature_dim = 80;
        config.model_config.zipformer_ctc.model = zipformerQnnLib.c_str();
#if defined(SHERPA_C_API_HAS_QNN_FIELDS)
        config.model_config.zipformer_ctc.qnn_backend_lib = qnnBackendLib.c_str();
        // Context binary fast path: sherpa saves/loads model.bin via
        // CreateContextBinary once libmodel.so has been initialized.
        // NB: keep the std::string alive while the recognizer is created —
        // a temporary's c_str() would dangle past the statement.
        std::string zipformerContextBinaryPath = modelDir + "/model.bin";
        config.model_config.zipformer_ctc.qnn_context_binary = zipformerContextBinaryPath.c_str();
        config.model_config.zipformer_ctc.qnn_system_lib = qnnSystemLib.c_str();
#endif
        config.model_config.tokens = tokensPath.c_str();
        config.model_config.num_threads = 1;
        config.model_config.provider = "qnn";
        config.model_config.debug = 0;
        config.decoding_method = "greedy_search";

        LOGI("Selected backend: %s", m_backendName.c_str());
        LOGI("QNN model lib: %s", zipformerQnnLib.c_str());
        LOGI("Creating offline QNN recognizer...");
        m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
        if (!m_impl->offlineRecognizer) {
            LOGE("Failed to create offline QNN recognizer");
            return false;
        }
        m_initialized = true;
        LOGI("Initialized OK, backend=%s", m_backendName.c_str());
        return true;
    }

    if (useParaformerQnn) {
        m_backendType = BackendType::ParaformerQnn;
        m_backendName = "paraformer_qnn";

        std::string htpExtensionsLib = qnnLibDir.empty()
            ? "libQnnHtpNetRunExtensions.so"
            : (qnnLibDir + "/libQnnHtpNetRunExtensions.so");
        std::string qnnBackendLib = qnnLibDir.empty()
            ? "libQnnHtp.so"
            : (qnnLibDir + "/libQnnHtp.so");
        if (!fileExists(qnnBackendLib)) {
            qnnBackendLib = modelDir + "/libQnnHtp.so";
        }
        if (!fileExists(qnnBackendLib)) {
            qnnBackendLib = "libQnnHtp.so";
        }
        std::string qnnSystemLib = qnnLibDir.empty()
            ? "libQnnSystem.so"
            : (qnnLibDir + "/libQnnSystem.so");
        if (!fileExists(qnnSystemLib)) {
            qnnSystemLib = modelDir + "/libQnnSystem.so";
        }
        if (!fileExists(qnnSystemLib)) {
            qnnSystemLib = "libQnnSystem.so";
        }
        std::string htpConfigPath = modelDir + "/htp_config.json";
        if (writeQnnHtpConfig(htpConfigPath, modelDir)) {
            setenv("SHERPA_ONNX_QNN_HTP_EXTENSIONS_LIB", htpExtensionsLib.c_str(), 1);
            setenv("SHERPA_ONNX_QNN_HTP_EXTENSIONS_CONFIG", htpConfigPath.c_str(), 1);
            unsetenv("SHERPA_ONNX_QNN_HTP_SIGNED_PD");
            LOGI("QNN HTP extensions lib: %s", htpExtensionsLib.c_str());
            LOGI("QNN HTP config: %s", htpConfigPath.c_str());
            LOGI("QNN HTP vtcm_mb: %d", readQnnVtcmMb(modelDir));
            LOGI("QNN HTP soc_id: %d, dsp_arch: %s", readQnnSocId(modelDir), readQnnDspArch(modelDir).c_str());
        }

        // Paraformer QNN: v1.13.x C-API uses separate encoder/decoder/predictor
        // fields pointing at the QAIRT libmodel.so / context binaries. Without a
        // context binary, sherpa inits from the model libs (InitFromModelLib).
        SherpaOnnxOfflineRecognizerConfig config;
        memset(&config, 0, sizeof(config));
        config.feat_config.sample_rate = 16000;
        config.feat_config.feature_dim = 80;
#if defined(SHERPA_C_API_HAS_QNN_FIELDS)
        config.model_config.paraformer.encoder = paraformerQnnEncoderLib.c_str();
        config.model_config.paraformer.predictor = paraformerQnnPredictorLib.c_str();
        config.model_config.paraformer.decoder = paraformerQnnDecoderLib.c_str();
        config.model_config.paraformer.qnn_backend_lib = qnnBackendLib.c_str();
        config.model_config.paraformer.qnn_context_binary = "";
        config.model_config.paraformer.qnn_system_lib = "";
#else
        std::string paraformerQnnModelPaths = paraformerQnnEncoderLib + "," + paraformerQnnPredictorLib + "," + paraformerQnnDecoderLib;
        config.model_config.paraformer.model = paraformerQnnModelPaths.c_str();
#endif
        config.model_config.tokens = tokensPath.c_str();
        config.model_config.num_threads = 1;
        config.model_config.provider = "qnn";
        config.model_config.debug = 0;
        config.decoding_method = "greedy_search";

        LOGI("Selected backend: %s", m_backendName.c_str());
#if defined(SHERPA_C_API_HAS_QNN_FIELDS)
        LOGI("Paraformer QNN encoder: %s", paraformerQnnEncoderLib.c_str());
        LOGI("Paraformer QNN predictor: %s", paraformerQnnPredictorLib.c_str());
        LOGI("Paraformer QNN decoder: %s", paraformerQnnDecoderLib.c_str());
#else
        LOGI("Paraformer QNN model paths: %s", paraformerQnnModelPaths.c_str());
#endif
        LOGI("QNN backend lib: %s", qnnBackendLib.c_str());
        LOGI("QNN system lib: %s", qnnSystemLib.c_str());
        LOGI("Creating offline Paraformer QNN recognizer...");
        m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
        if (!m_impl->offlineRecognizer) {
            LOGE("Failed to create offline Paraformer QNN recognizer");
            return false;
        }
        m_initialized = true;
        LOGI("Initialized OK, backend=%s", m_backendName.c_str());
        return true;
    }
#else
    if (useSenseVoiceQnn) {
        LOGI("SenseVoice QNN model present but APK was built without STT_USE_QNN");
    }
#endif

    if (useSenseVoiceCpu) {
        m_backendType = BackendType::SenseVoiceQnn;  // reuse the enum slot; name differs below
        m_backendName = "sensevoice_cpu";

        const int cpuFallbackThreads = readCpuFallbackThreads(modelDir);

        SherpaOnnxOfflineRecognizerConfig config;
        memset(&config, 0, sizeof(config));
        config.feat_config.sample_rate = 16000;
        config.feat_config.feature_dim = 80;
        config.model_config.sense_voice.model = paraformerOfflineModel.c_str();
        config.model_config.sense_voice.language = "auto";
        config.model_config.sense_voice.use_itn = 1;
        config.model_config.tokens = tokensPath.c_str();
        config.model_config.num_threads = cpuFallbackThreads;
        config.model_config.provider = "cpu";
        config.model_config.debug = 0;
        config.decoding_method = "greedy_search";

        LOGI("Selected backend: %s", m_backendName.c_str());
        LOGI("SenseVoice CPU model: %s", paraformerOfflineModel.c_str());
        m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
        if (!m_impl->offlineRecognizer) {
            LOGE("Failed to create SenseVoice CPU recognizer");
            return false;
        }
        m_initialized = true;
        LOGI("Initialized OK, backend=%s", m_backendName.c_str());
        return true;
    }

    if (useParaformerXnnpack) {
        m_backendType = BackendType::ParaformerXnnpack;
        m_backendName = "paraformer_xnnpack";

        const int cpuFallbackThreads = readCpuFallbackThreads(modelDir);

        SherpaOnnxOfflineRecognizerConfig config;
        memset(&config, 0, sizeof(config));
        config.model_config.paraformer.model = paraformerOfflineModel.c_str();
        config.model_config.tokens = tokensPath.c_str();
        config.model_config.model_type = "paraformer";
        config.model_config.provider = "xnnpack";
        config.model_config.num_threads = cpuFallbackThreads;
        config.feat_config.sample_rate = 16000;
        config.feat_config.feature_dim = 80;
        config.decoding_method = "greedy_search";

        LOGI("Selected backend: %s", m_backendName.c_str());
        LOGI("Paraformer XNNPACK model: %s", paraformerOfflineModel.c_str());
        LOGI("CPU fallback threads: %d", cpuFallbackThreads);
        LOGI("Creating offline Paraformer XNNPACK recognizer...");
        m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
        if (!m_impl->offlineRecognizer) {
            LOGE("Failed to create Paraformer XNNPACK recognizer, falling back to CPU");
            config.model_config.provider = "cpu";
            m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
            if (!m_impl->offlineRecognizer) {
                LOGE("Failed to create Paraformer CPU fallback recognizer");
                return false;
            }
            m_backendName = "paraformer_cpu";
            LOGI("Using CPU provider for Paraformer (XNNPACK not available)");
        } else {
            LOGI("Paraformer XNNPACK recognizer created successfully");
        }
        m_initialized = true;
        LOGI("Initialized OK, backend=%s", m_backendName.c_str());
        return true;
    }

    if (useFireRedAsr2Ctc) return initFireRedCpu(modelDir);

#if STT_USE_QNN
    if (useQwen3AsrQnn) {
        m_backendType = BackendType::Qwen3AsrQnn;
        m_backendName = "qwen3_asr_qnn";

        LOGI("Selected backend: %s", m_backendName.c_str());
        LOGI("Qwen3 QNN decoder lib: %s", qwen3QnnDecoderLibPath.c_str());
        LOGI("Qwen3 QNN runtime dir: %s", qnnLibDir.c_str());
        LOGI("Qwen3 QNN conv frontend lib: %s", qwen3QnnConvFrontendPath.c_str());
        LOGI("Qwen3 QNN encoder lib: %s", qwen3QnnEncoderPath.c_str());
        LOGI("Qwen3 QNN tokenizer: %s", qwen3QnnTokenizerPath.c_str());
        
        // Initialize Qwen3 QNN backend
        m_impl->qwen3QnnBackend = std::make_unique<Qwen3QnnBackend>();
        if (!m_impl->qwen3QnnBackend->init(qwen3QnnModelDir, qnnLibDir)) {
            LOGE("Failed to initialize Qwen3 QNN backend");
            m_impl->qwen3QnnBackend.reset();
            
            // Fall back to CPU
            LOGI("Falling back to Qwen3 CPU backend");
            m_backendType = BackendType::Qwen3AsrCpu;
            m_backendName = "qwen3_asr_cpu";
            
            // Try CPU fallback
            if (useQwen3Asr) {
                LOGI("Attempting CPU fallback...");
                // CPU fallback will be handled below
            } else {
                LOGE("No CPU fallback available");
                return false;
            }
        } else {
            // Initialize tokenizer
            m_impl->qwen3Tokenizer = std::make_unique<Qwen3Tokenizer>();
            if (!m_impl->qwen3Tokenizer->load(qwen3QnnTokenizerPath)) {
                LOGE("Failed to load tokenizer");
                m_impl->qwen3Tokenizer.reset();
                return false;  // No request can decode without the tokenizer.
            }
            
#if STT_QWEN_STARTUP_PROBES
            // Gate A: Runtime Encoding Audit - log HTP tensor encodings after finalize
            LOGI("Running runtime encoding audit...");
            m_impl->qwen3QnnBackend->auditRuntimeEncodings();

            // Run decoder smoke test to verify numeric alignment
            LOGI("Running decoder smoke test...");
            if (m_impl->qwen3QnnBackend->runDecoderSmokeTest()) {
                LOGI("Decoder smoke test passed");
            } else {
                LOGW("Decoder smoke test failed - check logs for details");
                // Continue anyway for now, but log the failure
            }

            // Gate 1: KV Influence Probe - prove non-zero KV changes logits
            LOGI("Running KV influence probe...");
            if (m_impl->qwen3QnnBackend->runKvInfluenceProbe()) {
                LOGI("KV influence probe PASSED - non-zero KV changes logits");
            } else {
                LOGE("KV influence probe FAILED - KV has no effect on output!");
            }
#endif

            m_initialized = true;
            LOGI("Initialized OK, backend=%s", m_backendName.c_str());
            return true;
        }
    }
#endif

#if STT_USE_QNN
    if (useQwen3Asr) return initQwen3Cpu(qwen3CpuModelDir);
#else
    if (useQwen3Asr) {
        LOGE("Qwen3-ASR requires the default QNN APK build because the CPU library bundle is older than the Qwen3 C API");
        return false;
    }
#endif

    if (useZipformer) {
        SherpaOnnxOfflineRecognizerConfig config{};
        config.feat_config.sample_rate = 16000;
        config.feat_config.feature_dim = 80;
        config.model_config.zipformer_ctc.model = zipformerPath.c_str();
        config.model_config.tokens = tokensPath.c_str();
        config.model_config.num_threads = readCpuFallbackThreads(modelDir);
        config.model_config.provider = "cpu";
        config.decoding_method = "greedy_search";

        m_impl->offlineRecognizer = SherpaOnnxCreateOfflineRecognizer(&config);
        if (!m_impl->offlineRecognizer) {
            LOGE("Failed to create offline Zipformer CTC recognizer");
            return false;
        }
        m_backendType = BackendType::ZipformerCtc;
        m_backendName = "zipformer_ctc";
        m_initialized = true;
        LOGI("Initialized OK, backend=%s", m_backendName.c_str());
        return true;
    }

    if (!useParaformer) {
        LOGE("No supported model set found in %s", modelDir.c_str());
        LOGE("Expected SenseVoice QNN: model.bin/libmodel.so + tokens.txt");
        LOGE("Expected Zipformer CTC: model.int8.onnx + bbpe.model + tokens.txt");
        LOGE("Expected Paraformer fallback: encoder.int8.onnx + decoder.int8.onnx + tokens.txt");
        LOGE("Expected Paraformer QNN: libencoder.so + libpredictor.so + libdecoder.so + tokens.txt");
        LOGE("Expected Paraformer XNNPACK: model.int8.onnx or model.onnx + tokens.txt");
#if STT_USE_QNN
        LOGE("Expected Qwen3-ASR CPU: conv_frontend.onnx + encoder.int8.onnx + decoder.int8.onnx + tokenizer/");
#endif
        return false;
    }
    
    SherpaOnnxOnlineRecognizerConfig config;
    memset(&config, 0, sizeof(config));
    
    config.feat_config.sample_rate = 16000;
    config.feat_config.feature_dim = 80;

    m_backendType = BackendType::Paraformer;
    m_backendName = "paraformer";
    config.model_config.paraformer.encoder = encoderPath.c_str();
    config.model_config.paraformer.decoder = decoderPath.c_str();
    config.model_config.model_type = "paraformer";
    LOGI("Selected backend: %s", m_backendName.c_str());

    const int cpuFallbackThreads = readCpuFallbackThreads(modelDir);
    config.model_config.tokens = tokensPath.c_str();
    config.model_config.num_threads = cpuFallbackThreads;
    config.model_config.provider = "cpu";
    config.model_config.debug = 0;
    
    config.decoding_method = "greedy_search";
    config.enable_endpoint = 1;
    config.rule1_min_trailing_silence = 0.5f;
    config.rule2_min_trailing_silence = 1.0f;
    config.rule3_min_utterance_length = 3.0f;
    
    LOGI("CPU fallback threads: %d", cpuFallbackThreads);
    LOGI("Creating online recognizer...");
    m_impl->recognizer = SherpaOnnxCreateOnlineRecognizer(&config);
    
    if (!m_impl->recognizer) {
        LOGE("Failed to create online recognizer");
        return false;
    }
    
    m_initialized = true;
    LOGI("Initialized OK, backend=%s", m_backendName.c_str());
    return true;
}

RecognitionOutcome SttEngine::recognize(std::span<const float> audio,
                                              const std::atomic<bool>* keepRunning) {
    const auto cancelled = [keepRunning] { return keepRunning && !keepRunning->load(); };
    if (cancelled()) return std::unexpected(RecognitionError::Cancelled);
    if (audio.empty() || audio.size() > static_cast<size_t>(std::numeric_limits<int32_t>::max())) {
        return std::unexpected(RecognitionError::InvalidAudio);
    }
    if (!m_initialized) return std::unexpected(RecognitionError::NotInitialized);
    const float* samples = audio.data();
    const size_t numSamples = audio.size();
    RecognizedSpeech result;

#if STT_HAVE_QWEN_AR1
    if (m_backendType == BackendType::Qwen3Ar1Qnn) {
        if (auto tokens = m_impl->qwenAr1->transcribe(audio, keepRunning)) {
            tokens->pop_back();  // The backend includes EOS in its token trace.
            // Some tokenizer versions omit the marker when decoding. Delimit at the ID.
            const int marker = m_impl->qwen3Tokenizer->getTokenId("<asr_text>");
            const auto found = std::find(tokens->begin(), tokens->end(), marker);
            const auto begin = found == tokens->end() ? tokens->begin() : std::next(found);
            const std::vector<int64_t> ids(begin, tokens->end());
            result.text = m_impl->qwen3Tokenizer->decode(ids);
            return result;
        }
        if (cancelled()) return std::unexpected(RecognitionError::Cancelled);
        if (!m_impl->qwenAr1CpuModelDir.empty()) {
            if (m_impl->reuseAr1CpuFallback) {
                const auto& dir = m_impl->qwenAr1CpuModelDir;
                const int threads = readCpuFallbackThreads(dir);
                auto hotwords = readQwen3Hotwords(dir);
                auto& cached = m_impl->ar1CpuFallback;
                if (cached && (threads != m_impl->ar1CpuThreads || hotwords != m_impl->ar1CpuHotwords)) {
                    cached.reset();
                }
                const bool warm = bool(cached);
                if (!warm) {
                    auto prepared = cacheAr1CpuFallback(threads, std::move(hotwords), keepRunning);
                    if (!prepared) return std::unexpected(prepared.error());
                }
                LOGI("AR1 CPU fallback lifetime: %s", warm ? "reused" : "created");
                LOGW("Qwen3 AR1 utterance retried on CPU");
                auto outcome = cached->recognize(audio, keepRunning);
                if ((!outcome && outcome.error() == RecognitionError::BackendFailure)
                    || (!warm && cancelled())) {
                    cached.reset();
                }
                return outcome;
            }
            SttEngine fallback;
            if (fallback.initQwen3Cpu(m_impl->qwenAr1CpuModelDir)) {
                LOGW("Qwen3 AR1 utterance retried on CPU");
                return fallback.recognize(audio, keepRunning);
            }
        }
        return std::unexpected(RecognitionError::BackendFailure);
    }
#endif

    // SenseVoice CPU uses the same sherpa offline result/metadata API as QNN.
    if (m_backendType == BackendType::SenseVoiceQnn) {
        if (!m_impl->offlineRecognizer) return std::unexpected(RecognitionError::BackendFailure);

        const SherpaOnnxOfflineStream* stream = SherpaOnnxCreateOfflineStream(m_impl->offlineRecognizer);
        if (!stream) return std::unexpected(RecognitionError::BackendFailure);

        SherpaOnnxAcceptWaveformOffline(stream, 16000, samples, static_cast<int32_t>(numSamples));
        SherpaOnnxDecodeOfflineStream(m_impl->offlineRecognizer, stream);
        const SherpaOnnxOfflineRecognizerResult* res = SherpaOnnxGetOfflineStreamResult(stream);

        const bool hasResult = res != nullptr;
        if (hasResult) {
            if (res->text) result.text = res->text;
            if (res->json) {
                auto metadata = parseSenseVoiceMetadata(res->json);
                result.emotion = metadata.emotion;
                result.event = metadata.event;
            }
            SherpaOnnxDestroyOfflineRecognizerResult(res);
        } else {
            LOGI("Result is null");
        }
        SherpaOnnxDestroyOfflineStream(stream);
        if (!hasResult) return std::unexpected(RecognitionError::BackendFailure);
        return result;
    }

    if (m_backendType == BackendType::ZipformerCtc || m_backendType == BackendType::ZipformerCtcQnn) {
        if (!m_impl->offlineRecognizer) return std::unexpected(RecognitionError::BackendFailure);

        const SherpaOnnxOfflineStream* stream = SherpaOnnxCreateOfflineStream(m_impl->offlineRecognizer);
        if (!stream) return std::unexpected(RecognitionError::BackendFailure);

        SherpaOnnxAcceptWaveformOffline(stream, 16000, samples, static_cast<int32_t>(numSamples));

        const auto decodeStart = std::chrono::steady_clock::now();
        SherpaOnnxDecodeOfflineStream(m_impl->offlineRecognizer, stream);
        const auto decodeEnd = std::chrono::steady_clock::now();
        const long decodeMs = static_cast<long>(
            std::chrono::duration_cast<std::chrono::milliseconds>(decodeEnd - decodeStart).count());
        const long audioMs = static_cast<long>(numSamples * 1000 / 16000);

        const SherpaOnnxOfflineRecognizerResult* res = SherpaOnnxGetOfflineStreamResult(stream);

        const bool hasResult = res != nullptr;
        if (hasResult) {
            if (res->text) result.text = res->text;
            LOGI("Decode time: %ld ms (audio %ld ms)", decodeMs, audioMs);
            SherpaOnnxDestroyOfflineRecognizerResult(res);
        } else {
            LOGI("Result is null");
        }
        SherpaOnnxDestroyOfflineStream(stream);
        if (!hasResult) return std::unexpected(RecognitionError::BackendFailure);
        return result;
    }

#if STT_USE_QNN
    if (m_backendType == BackendType::ParaformerQnn) {
        if (!m_impl->offlineRecognizer) return std::unexpected(RecognitionError::BackendFailure);

        const SherpaOnnxOfflineStream* stream = SherpaOnnxCreateOfflineStream(m_impl->offlineRecognizer);
        if (!stream) return std::unexpected(RecognitionError::BackendFailure);

        SherpaOnnxAcceptWaveformOffline(stream, 16000, samples, static_cast<int32_t>(numSamples));

        const auto decodeStart = std::chrono::steady_clock::now();
        SherpaOnnxDecodeOfflineStream(m_impl->offlineRecognizer, stream);
        const auto decodeEnd = std::chrono::steady_clock::now();
        const long decodeMs = static_cast<long>(
            std::chrono::duration_cast<std::chrono::milliseconds>(decodeEnd - decodeStart).count());
        const long audioMs = static_cast<long>(numSamples * 1000 / 16000);

        const SherpaOnnxOfflineRecognizerResult* res = SherpaOnnxGetOfflineStreamResult(stream);

        const bool hasResult = res != nullptr;
        if (hasResult) {
            if (res->text) result.text = res->text;
            LOGI("Decode time: %ld ms", decodeMs);
            __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D3",
                "backend=%s decode_ms=%ld audio_ms=%ld", m_backendName.c_str(), decodeMs, audioMs);
            SherpaOnnxDestroyOfflineRecognizerResult(res);
        } else {
            LOGI("Result is null");
        }
        SherpaOnnxDestroyOfflineStream(stream);
        if (!hasResult) return std::unexpected(RecognitionError::BackendFailure);
        return result;
    }
#endif

    if (m_backendType == BackendType::ParaformerXnnpack) {
        if (!m_impl->offlineRecognizer) return std::unexpected(RecognitionError::BackendFailure);

        const SherpaOnnxOfflineStream* stream = SherpaOnnxCreateOfflineStream(m_impl->offlineRecognizer);
        if (!stream) return std::unexpected(RecognitionError::BackendFailure);

        SherpaOnnxAcceptWaveformOffline(stream, 16000, samples, static_cast<int32_t>(numSamples));
        SherpaOnnxDecodeOfflineStream(m_impl->offlineRecognizer, stream);

        const SherpaOnnxOfflineRecognizerResult* res = SherpaOnnxGetOfflineStreamResult(stream);
        const bool hasResult = res != nullptr;
        if (hasResult) {
            if (res->text) result.text = res->text;
            SherpaOnnxDestroyOfflineRecognizerResult(res);
        } else {
            LOGI("Result is null");
        }
        SherpaOnnxDestroyOfflineStream(stream);
        if (!hasResult) return std::unexpected(RecognitionError::BackendFailure);
        return result;
    }

    #if STT_USE_QNN
    if (m_backendType == BackendType::FireRedAsr2CtcQnn) {
        if (!m_impl->fireRedCtcQnn && !m_impl->fireRedModelLib) return std::unexpected(RecognitionError::BackendFailure);

        // CMVN source: prefer the ORT backend's metadata-based values; the
        // model-lib backend falls back to cmvn.txt in the model dir.
        const float* mean = nullptr;
        const float* inv = nullptr;
        int dim = 0;
        if (m_impl->fireRedCtcQnn && m_impl->fireRedCtcQnn->cmvn(&mean, &inv, &dim)) {
            // ok
        } else if (m_impl->fireRedModelLib && m_impl->fireRedModelLib->cmvn(&mean, &inv, &dim)) {
            // ok
        } else {
            mean = nullptr;
        }

        int frames = 0;
        const auto featStart = std::chrono::steady_clock::now();
        std::vector<float> feats = extractFireRedFbank(samples, numSamples, &frames);
        const auto featEnd = std::chrono::steady_clock::now();
        if (feats.empty() || frames < 1) {
            LOGI("FireRed QNN: no fbank frames");
            return std::unexpected(RecognitionError::InvalidAudio);
        }
        {
            float fmin = feats[0], fmax = feats[0];
            double fsum = 0.0;
            for (float v : feats) {
                if (v < fmin) fmin = v;
                if (v > fmax) fmax = v;
                fsum += v;
            }
            __android_log_print(ANDROID_LOG_INFO, "FireRedQnn",
                "fbank stats: frames=%d min=%.3f max=%.3f mean=%.3f",
                frames, fmin, fmax, fsum / feats.size());
        }
        // Per-dim CMVN from the model metadata (matches sherpa-onnx
        // OfflineFireRedAsrCtcModel::NormalizeFeatures). The waveform was
        // scaled to the int16 range before fbank, which is what the
        // exported cmvn_mean/inv_stddev were computed on.
        if (mean != nullptr && dim == 80) {
            float* p = feats.data();
            for (int i = 0; i < frames; ++i) {
                for (int k = 0; k < dim; ++k) {
                    p[k] = (p[k] - mean[k]) * inv[k];
                }
                p += dim;
            }
        }
        const long featMs = static_cast<long>(
            std::chrono::duration_cast<std::chrono::milliseconds>(featEnd - featStart).count());

        const auto decodeStart = std::chrono::steady_clock::now();
        std::string text;
        const bool ok = m_impl->fireRedModelLib
            ? m_impl->fireRedModelLib->recognize(feats.data(), frames, &text)
            : m_impl->fireRedCtcQnn->recognize(feats.data(), frames, &text);
        const auto decodeEnd = std::chrono::steady_clock::now();
        const long decodeMs = static_cast<long>(
            std::chrono::duration_cast<std::chrono::milliseconds>(decodeEnd - decodeStart).count());

        if (!ok) {
            LOGE("FireRed QNN recognize failed");
            return std::unexpected(RecognitionError::BackendFailure);
        }

        result.text = std::move(text);
        const long audioMs = static_cast<long>(numSamples * 1000 / 16000);
        LOGI("Decode time: %ld ms (feat %ld ms, qnn %d ms)", decodeMs, featMs,
             m_impl->fireRedModelLib ? m_impl->fireRedModelLib->lastDecodeMs()
                                     : m_impl->fireRedCtcQnn->lastDecodeMs());
        __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D4",
            "backend=%s decode_ms=%ld feat_ms=%ld audio_ms=%ld qnn=%d",
            m_backendName.c_str(), decodeMs, featMs, audioMs,
            m_impl->fireRedModelLib ? (m_impl->fireRedModelLib->qnnActive() ? 1 : 0)
                                    : (m_impl->fireRedCtcQnn->qnnActive() ? 1 : 0));
        return result;
    }
#endif

    if (m_backendType == BackendType::FireRedAsr2Ctc) {
        if (!m_impl->offlineRecognizer) return std::unexpected(RecognitionError::BackendFailure);

        const SherpaOnnxOfflineStream* stream = SherpaOnnxCreateOfflineStream(m_impl->offlineRecognizer);
        if (!stream) return std::unexpected(RecognitionError::BackendFailure);

        SherpaOnnxAcceptWaveformOffline(stream, 16000, samples, static_cast<int32_t>(numSamples));

        const auto decodeStart = std::chrono::steady_clock::now();
        SherpaOnnxDecodeOfflineStream(m_impl->offlineRecognizer, stream);
        const auto decodeEnd = std::chrono::steady_clock::now();
        const long decodeMs = static_cast<long>(
            std::chrono::duration_cast<std::chrono::milliseconds>(decodeEnd - decodeStart).count());
        const long audioMs = static_cast<long>(numSamples * 1000 / 16000);

        const SherpaOnnxOfflineRecognizerResult* res = SherpaOnnxGetOfflineStreamResult(stream);
        const bool hasResult = res != nullptr;
        if (hasResult) {
            if (res->text) result.text = res->text;
            LOGI("Decode time: %ld ms", decodeMs);
            __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D3",
                "backend=%s decode_ms=%ld audio_ms=%ld", m_backendName.c_str(), decodeMs, audioMs);
            SherpaOnnxDestroyOfflineRecognizerResult(res);
        } else {
            LOGI("Result is null");
        }
        SherpaOnnxDestroyOfflineStream(stream);
        if (!hasResult) return std::unexpected(RecognitionError::BackendFailure);
        return result;
    }

    if (m_backendType == BackendType::Qwen3AsrCpu) {
        if (!m_impl->offlineRecognizer) return std::unexpected(RecognitionError::BackendFailure);

        const long audioDurationMs = static_cast<long>(numSamples * 1000 / 16000);
        __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D1",
            "audio_duration_ms=%ld audio_samples=%zu", audioDurationMs, numSamples);

        const SherpaOnnxOfflineStream* stream = SherpaOnnxCreateOfflineStream(m_impl->offlineRecognizer);
        if (!stream) {
            __android_log_print(ANDROID_LOG_ERROR, "STT_GATE_D1", "stream_create_failed");
            return std::unexpected(RecognitionError::BackendFailure);
        }

        SherpaOnnxAcceptWaveformOffline(stream, 16000, samples, static_cast<int32_t>(numSamples));

        const long rssBefore = readRssKb();
        __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D1",
            "decode_start rss_before_kb=%ld", rssBefore);

        const auto decodeStart = std::chrono::steady_clock::now();
        SherpaOnnxDecodeOfflineStream(m_impl->offlineRecognizer, stream);
        const auto decodeEnd = std::chrono::steady_clock::now();
        const long decodeMs = static_cast<long>(
            std::chrono::duration_cast<std::chrono::milliseconds>(decodeEnd - decodeStart).count());

        const long rssAfter = readRssKb();
        __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D1",
            "decode_done total_ms=%ld rss_after_kb=%ld rss_delta_kb=%ld",
            decodeMs, rssAfter, rssAfter - rssBefore);

        const SherpaOnnxOfflineRecognizerResult* res = SherpaOnnxGetOfflineStreamResult(stream);

        const bool hasResult = res != nullptr;
        if (hasResult) {
            if (res->text) result.text = res->text;
            __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D1",
                "result=available");
            SherpaOnnxDestroyOfflineRecognizerResult(res);
        } else {
            __android_log_print(ANDROID_LOG_INFO, "STT_GATE_D1", "result=null");
            LOGI("Result is null");
        }
        SherpaOnnxDestroyOfflineStream(stream);
        if (!hasResult) return std::unexpected(RecognitionError::BackendFailure);
        return result;
    }

#if STT_USE_QNN
    if (m_backendType == BackendType::Qwen3AsrQnn) {
        if (!m_impl->qwen3QnnBackend || !m_impl->qwen3QnnBackend->isInitialized()) {
            LOGE("Qwen3 QNN backend not initialized");
            return std::unexpected(RecognitionError::BackendFailure);
        }
        if (!m_impl->qwen3Tokenizer || !m_impl->qwen3Tokenizer->isLoaded()) {
            LOGE("Qwen3 tokenizer not initialized");
            return std::unexpected(RecognitionError::BackendFailure);
        }
        
        LOGI("Qwen3 QNN recognition started");

        int featFrames = 0;
        const std::vector<float> whisperFeatures = extractQwen3WhisperFeatures(samples, numSamples, &featFrames);
        if (whisperFeatures.empty() || featFrames < 2) {
            LOGE("Whisper feature extraction failed");
            return std::unexpected(RecognitionError::BackendFailure);
        }

        std::vector<float> convOutput;
        int convFrames = 0;
        if (!m_impl->qwen3QnnBackend->runConvFrontend(
                whisperFeatures.data(), featFrames, &convOutput, &convFrames)) {
            LOGE("Conv frontend failed");
            return std::unexpected(RecognitionError::BackendFailure);
        }
        LOGI("Conv frontend completed");

        const int expectedAudioTokenLen = featToAudioTokensLen(featFrames, kQwen3ChunkSize);
        const int decoderFrameCapacity = m_impl->qwen3QnnBackend->getAudioFeatureFrameCapacity();
        const int validAudioTokens = std::min({expectedAudioTokenLen, convFrames, decoderFrameCapacity > 0 ? decoderFrameCapacity : convFrames});
        std::vector<float> audioFeatures;
        if (!m_impl->qwen3QnnBackend->runEncoder(
                convOutput.data(), convFrames, validAudioTokens, &audioFeatures)) {
            LOGE("Encoder failed");
            return std::unexpected(RecognitionError::BackendFailure);
        }
        LOGI("Encoder completed");

        const int encoderOutputFrames = convFrames;
        std::vector<float> decoderAudioFeatures = trimAudioFeaturesForDecoder(
            audioFeatures, encoderOutputFrames, 1024, validAudioTokens);
        if (decoderAudioFeatures.empty()) {
            LOGE("Decoder audio feature trim failed");
            return std::unexpected(RecognitionError::BackendFailure);
        }

#if STT_QWEN_STARTUP_PROBES
        // [DIAG-audio-features] Log trimmed audio features range
        {
            float minVal = std::numeric_limits<float>::max();
            float maxVal = std::numeric_limits<float>::lowest();
            float sum = 0.0f;
            size_t nonzero = 0;
            for (size_t i = 0; i < decoderAudioFeatures.size(); ++i) {
                minVal = std::min(minVal, decoderAudioFeatures[i]);
                maxVal = std::max(maxVal, decoderAudioFeatures[i]);
                sum += decoderAudioFeatures[i];
                if (decoderAudioFeatures[i] != 0.0f) ++nonzero;
            }
            LOGI("[DIAG-audio-features] decoder input: count=%zu, min=%.6f, max=%.6f, sum=%.2f, nonzero=%zu",
                 decoderAudioFeatures.size(), minVal, maxVal, sum, nonzero);
        }

#endif
        m_impl->qwen3QnnBackend->resetState();

        int promptAudioTokenLen = 0;
        const auto promptIds = buildQwen3Prompt(
            *m_impl->qwen3Tokenizer,
            validAudioTokens,
            "",
            "",
            nullptr,
            &promptAudioTokenLen);

        // 如果 prompt 裁剪了 audio_pad，也裁剪 decoder 的 audio features
        if (promptAudioTokenLen < validAudioTokens && promptAudioTokenLen > 0) {
            LOGI("[DIAG] audio features trimmed to match prompt: %d -> %d", validAudioTokens, promptAudioTokenLen);
            decoderAudioFeatures = trimAudioFeaturesForDecoder(
                audioFeatures, encoderOutputFrames, 1024, promptAudioTokenLen);
            if (decoderAudioFeatures.empty()) {
                LOGE("Decoder audio feature re-trim failed after prompt truncation");
                return std::unexpected(RecognitionError::BackendFailure);
            }
        }

#if STT_QWEN_STARTUP_PROBES
        std::vector<int> generatedTokens;
#endif
        auto decoded = generateQwen3Text(
            *m_impl->qwen3QnnBackend,
            *m_impl->qwen3Tokenizer,
            promptIds,
            decoderAudioFeatures
#if STT_QWEN_STARTUP_PROBES
            , &generatedTokens
#endif
        );
        if (!decoded) return std::unexpected(decoded.error());
        result.text = std::move(*decoded);

#if STT_QWEN_STARTUP_PROBES
        // Gate 3: dump per-step diagnostic records
        m_impl->qwen3QnnBackend->dumpDiagRecords();

#endif
        LOGI("Qwen3 QNN recognition completed");
        return result;
    }
#endif

    if (!m_impl->recognizer) return std::unexpected(RecognitionError::BackendFailure);
    
    const SherpaOnnxOnlineStream* stream = SherpaOnnxCreateOnlineStream(m_impl->recognizer);
    if (!stream) return std::unexpected(RecognitionError::BackendFailure);
    
    // Feed audio in chunks with interleaved decode
    size_t offset = 0;
    const size_t chunk = 1600; // 0.1 second chunks
    while (offset < numSamples) {
        size_t n = (offset + chunk > numSamples) ? (numSamples - offset) : chunk;
        SherpaOnnxOnlineStreamAcceptWaveform(stream, 16000, samples + offset, static_cast<int32_t>(n));
        offset += n;
        int d = 5;
        while (d-- > 0 && SherpaOnnxIsOnlineStreamReady(m_impl->recognizer, stream)) {
            SherpaOnnxDecodeOnlineStream(m_impl->recognizer, stream);
        }
    }
    
    // Signal end of input and finalize
    SherpaOnnxOnlineStreamInputFinished(stream);
    SherpaOnnxOnlineStreamSetOption(stream, "is_final", "1");
    
    int d = 30;
    while (d-- > 0 && SherpaOnnxIsOnlineStreamReady(m_impl->recognizer, stream)) {
        SherpaOnnxDecodeOnlineStream(m_impl->recognizer, stream);
    }
    
    // Try getting result multiple times
    const SherpaOnnxOnlineRecognizerResult* res = nullptr;
    for (int i = 0; i < 5; i++) {
        res = SherpaOnnxGetOnlineStreamResult(m_impl->recognizer, stream);
        if (res) break;
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    
    const bool hasResult = res != nullptr;
    if (hasResult) {
        if (res->text) result.text = res->text;
        if (res->json) {
            auto metadata = parseSenseVoiceMetadata(res->json);
            result.emotion = metadata.emotion;
            result.event = metadata.event;
        }
        SherpaOnnxDestroyOnlineRecognizerResult(res);
    } else {
        LOGI("Result is null");
    }
    
    SherpaOnnxDestroyOnlineStream(stream);
    if (!hasResult) return std::unexpected(RecognitionError::BackendFailure);
    return result;
}

RecognizeResult SttEngine::recognize(const float* samples, size_t numSamples) {
    if (!samples) return {};
    auto outcome = recognize(std::span<const float>{samples, numSamples});
    if (!outcome) return {};
    return {std::move(*outcome), true};
}

bool SttEngine::isInitialized() const {
    return m_initialized;
}

uint32_t SttEngine::maxAudioSamples() const noexcept {
#if STT_HAVE_QWEN_AR1
    if (m_backendType == BackendType::Qwen3Ar1Qnn && m_impl->qwenAr1) {
        return m_impl->qwenAr1->maxAudioSamples();
    }
#endif
    return 0;
}

RecognitionTokenBudget SttEngine::tokenBudget() const noexcept {
#if STT_HAVE_QWEN_AR1
    if (m_backendType == BackendType::Qwen3Ar1Qnn && m_impl->qwenAr1) {
        return m_impl->qwenAr1->tokenBudget();
    }
#endif
    return {};
}

BackendType SttEngine::backendType() const {
    return m_backendType;
}

const std::string& SttEngine::backendName() const {
    return m_backendName;
}

#endif

}
