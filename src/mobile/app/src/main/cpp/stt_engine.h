#pragma once

#include <atomic>
#include <string>
#include <cstddef>
#include <cstdint>
#include <expected>
#include <memory>
#include <span>

namespace stt {

struct RecognizedSpeech {
    std::string text;
    std::string emotion = "NEUTRAL";
    std::string event = "Speech";
};

// Legacy pointer/count API; new callers use recognize(span).
struct RecognizeResult : RecognizedSpeech {
    bool success = false;
};

enum class RecognitionError { InvalidAudio, NotInitialized, BackendFailure, Cancelled };
// A successful decode with no speech has an empty text, not an error.
using RecognitionOutcome = std::expected<RecognizedSpeech, RecognitionError>;

struct SenseVoiceMetadata {
    std::string emotion = "NEUTRAL";
    std::string event = "Speech";
};

SenseVoiceMetadata parseSenseVoiceMetadata(const std::string& json);

enum class BackendType {
    Unknown,
    Paraformer,
    ZipformerCtc,
    SenseVoiceQnn,
    ParaformerQnn,
    Qwen3AsrCpu,
    Qwen3AsrQnn,       // Hybrid QNN Qwen3-ASR
    ParaformerXnnpack,  // ORT + XNNPACK offline Paraformer (model.onnx)
    FireRedAsr2Ctc,     // Offline FireRedASR2-CTC (model.int8.onnx, single pass)
    FireRedAsr2CtcQnn,  // FireRedASR2-CTC via ORT QNN EP (HTP) on QDQ uint8 model
    ZipformerCtcQnn,    // Offline Zipformer-CTC via sherpa QNN (libmodel.so, HTP)
    Qwen3Ar1Qnn
};

struct RecognitionTokenBudget {
    uint32_t modelWidth = 0;
    uint32_t contextTokens = 0;
    uint32_t maxNewTokens = 0;
    uint32_t preferredSamples = 0;
};

class SttEngine {
public:
    SttEngine();
    ~SttEngine();
    SttEngine(const SttEngine&) = delete;
    SttEngine& operator=(const SttEngine&) = delete;
    
    bool init(const std::string& modelDir, const std::string& qnnLibDir, bool fireRedCpuOnly = false);
    
    [[nodiscard]] RecognitionOutcome recognize(std::span<const float> audio,
                                               const std::atomic<bool>* keepRunning = nullptr);
    [[nodiscard]] RecognizeResult recognize(const float* samples, std::size_t numSamples);
    bool isInitialized() const;
    [[nodiscard]] uint32_t maxAudioSamples() const noexcept;
    [[nodiscard]] RecognitionTokenBudget tokenBudget() const noexcept;
    BackendType backendType() const;
    const std::string& backendName() const;
    
private:
    bool initFireRedCpu(const std::string& modelDir);
    bool initQwen3Cpu(const std::string& modelDir);
    bool initQwen3Cpu(const std::string& modelDir, int threads, const std::string& hotwords);
    std::expected<void, RecognitionError> cacheAr1CpuFallback(int threads, std::string hotwords,
                                                             const std::atomic<bool>* keepRunning);
    struct Impl;
    std::unique_ptr<Impl> m_impl;
    bool m_initialized = false;
    BackendType m_backendType = BackendType::Unknown;
    std::string m_backendName = "unknown";
};

}
