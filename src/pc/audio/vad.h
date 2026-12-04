#pragma once

#include <string>
#include <vector>
#include <functional>

namespace stt {

struct SpeechSegment {
    std::vector<float> samples;
    size_t start_sample;
    float start_time;
    float duration;
    bool continues_forced_split = false;
    bool ends_at_forced_split = false;
};

class Vad {
public:
    using SpeechCallback = std::function<void(const float*, size_t)>;
    using SegmentCallback = std::function<void(const SpeechSegment&)>;
    
    Vad();
    ~Vad();
    
    bool init(const std::string& modelPath, float speechThreshold = 0.45f, float endSilenceDuration = 0.9f,
              float minSpeechDuration = 0.3f, float maxSpeechDuration = 18.0f,
              const std::string& backend = "silero", const std::string& fallbackModelPath = "");
    void setThreshold(float threshold);
    void setCallbacks(SpeechCallback speechCb, SegmentCallback segmentCb);
    
    void process(const float* samples, size_t numSamples);
    void flush();
    void reset();
    
    bool isSpeech() const;
    bool isInSpeech() const;
    size_t fireRedEvaluatedSamples() const;
    
private:
    void detectSegment(bool forcedSplit = false);
    void updateSpeechState(bool isSpeech, const float* samples, size_t numSamples, float chunkDuration);
    
    struct Impl;
    Impl* m_impl = nullptr;
    
    float m_threshold = 0.45f;
    float m_endSilenceDuration = 0.9f;
    float m_minSpeechDuration = 0.3f;
    float m_maxSpeechDuration = 18.0f;
    int m_sampleRate = 16000;
    
    std::vector<float> m_buffer;
    bool m_inSpeech = false;
    bool m_continuesForcedSplit = false;
    size_t m_speechStartSample = 0;
    size_t m_processedSamples = 0;
    float m_silenceDuration = 0.0f;
    
    SpeechCallback m_speechCallback;
    SegmentCallback m_segmentCallback;
};

}
