#pragma once

#include <vector>
#include <string>
#include <chrono>
#include <cstdint>
#include <optional>

namespace stt {

struct AudioSegment {
    std::vector<float> samples;
    int64_t timestamp_ms;
    float duration;
    int segment_id;
    std::optional<size_t> source_start;
    size_t source_end = 0;
    bool joins_previous = false;
    uint64_t source_window = 0;
};

struct AudioSourceSpan {
    size_t chunk_offset;
    size_t samples;
    std::optional<size_t> capture_first;
    bool inserted_silence;
    uint64_t source_window = 0;
};

class AudioBuffer {
public:
    AudioBuffer();
    
    void setMergeWindow(float seconds);
    void setMaxSegments(int max);
    void setMaxDuration(float seconds);
    void setSeparator(const std::string& sep);
    void setInterSegmentSilence(float seconds);
    
    void addSegment(const float* samples, size_t numSamples,
                    std::optional<size_t> sourceStart = std::nullopt, uint64_t sourceWindow = 0);
    bool shouldSend(std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now()) const;
    bool hasData() const;
    
    std::vector<float> getMergedAudio();
    // A zero cap returns the legacy merge as one chunk (or none for empty audio).
    std::vector<std::vector<float>> getMergedAudioChunks(
        size_t maxSamples, size_t minSplitSamples = 0,
        std::vector<std::vector<AudioSourceSpan>>* sources = nullptr);
    void clear();
    
    int getSegmentCount() const;
    float getTotalDuration() const;
    float getTimeSinceLastSend() const;
    
private:
    std::vector<float> merge(std::vector<AudioSourceSpan>* source);
    std::vector<AudioSegment> m_segments;
    float m_mergeWindow = 1.5f;
    int m_maxSegments = 5;
    float m_maxDuration = 30.0f;
    float m_interSegmentSilence = 0.0f;
    std::string m_separator = "，";
    
    int m_nextSegmentId = 0;
    std::chrono::steady_clock::time_point m_lastSendTime;
    float m_totalDuration = 0.0f;
};

}
