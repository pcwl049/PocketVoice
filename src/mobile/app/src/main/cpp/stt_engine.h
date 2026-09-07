#pragma once

#include <string>
#include <vector>
#include <functional>

namespace stt {

struct RecognizeResult {
    std::string text;
    std::string emotion = "NEUTRAL";
    std::string event = "Speech";
    bool success = false;
};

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
    ZipformerCtcQnn     // Offline Zipformer-CTC via sherpa QNN (libmodel.so, HTP)
};

class SttEngine {
public:
    SttEngine();
    ~SttEngine();
    
    bool init(const std::string& modelDir, const std::string& qnnLibDir);
    
    RecognizeResult recognize(const float* samples, size_t numSamples);
    bool isInitialized() const;
    BackendType backendType() const;
    const std::string& backendName() const;
    
private:
    struct Impl;
    Impl* m_impl = nullptr;
    bool m_initialized = false;
    BackendType m_backendType = BackendType::Unknown;
    std::string m_backendName = "unknown";
};

}
