#include "buffer.h"
#include <algorithm>

namespace stt {

AudioBuffer::AudioBuffer() {
    m_lastSendTime = std::chrono::steady_clock::now();
}

void AudioBuffer::setMergeWindow(float seconds) {
    m_mergeWindow = seconds;
}

void AudioBuffer::setMaxSegments(int max) {
    m_maxSegments = max;
}

void AudioBuffer::setMaxDuration(float seconds) {
    m_maxDuration = seconds;
}

void AudioBuffer::setSeparator(const std::string& sep) {
    m_separator = sep;
}

void AudioBuffer::setInterSegmentSilence(float seconds) {
    m_interSegmentSilence = std::max(0.0f, seconds);
}

void AudioBuffer::addSegment(const float* samples, size_t numSamples, std::optional<size_t> sourceStart) {
    AudioSegment seg;
    size_t skip = 0;
    seg.source_start = sourceStart;
    if (sourceStart) {
        seg.source_end = *sourceStart + numSamples;
        if (!m_segments.empty()) {
            const auto& previous = m_segments.back();
            if (previous.source_start && *sourceStart >= *previous.source_start &&
                *sourceStart <= previous.source_end) {
                seg.joins_previous = true;
                skip = previous.source_end - *sourceStart;
                if (skip >= numSamples) return;
            }
        }
    }
    seg.samples.assign(samples + skip, samples + numSamples);
    seg.timestamp_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();
    seg.duration = static_cast<float>(seg.samples.size()) / 16000.0f;
    seg.segment_id = m_nextSegmentId++;
    
    m_segments.push_back(std::move(seg));
    m_totalDuration += seg.duration;
}

bool AudioBuffer::shouldSend(std::chrono::steady_clock::time_point now) const {
    if (m_segments.empty()) return false;
    
    const auto elapsed = std::chrono::duration<float>(now - m_lastSendTime).count();
    
    if (elapsed >= m_mergeWindow) return true;
    if ((int)m_segments.size() >= m_maxSegments) return true;
    if (m_totalDuration >= m_maxDuration) return true;
    
    return false;
}

bool AudioBuffer::hasData() const {
    return !m_segments.empty();
}

std::vector<float> AudioBuffer::getMergedAudio() {
    std::vector<float> merged;
    
    size_t totalSamples = 0;
    for (const auto& seg : m_segments) {
        totalSamples += seg.samples.size();
    }
    
    merged.reserve(totalSamples);
    
    const size_t silenceSamples = static_cast<size_t>(m_interSegmentSilence * 16000.0f);
    for (size_t i = 0; i < m_segments.size(); ++i) {
        const auto& seg = m_segments[i];
        if (i > 0 && silenceSamples > 0 && !seg.joins_previous) {
            merged.insert(merged.end(), silenceSamples, 0.0f);
        }
        merged.insert(merged.end(), seg.samples.begin(), seg.samples.end());
    }
    
    m_lastSendTime = std::chrono::steady_clock::now();
    
    return merged;
}

std::vector<std::vector<float>> AudioBuffer::getMergedAudioChunks(size_t maxSamples, size_t minSplitSamples) {
    std::vector<std::vector<float>> chunks;
    if (maxSamples == 0) {
        auto merged = getMergedAudio();
        if (!merged.empty()) chunks.push_back(std::move(merged));
        return chunks;
    }

    std::vector<float> current;
    const auto flush = [&] {
        if (!current.empty()) {
            chunks.emplace_back();
            chunks.back().swap(current);
        }
    };
    const size_t silenceSamples = static_cast<size_t>(m_interSegmentSilence * 16000.0f);
    for (size_t i = 0; i < m_segments.size(); ++i) {
        // Append exactly one original gap, never a new gap at a chunk boundary.
        size_t gap = i == 0 || m_segments[i].joins_previous ? 0 : silenceSamples;
        while (gap > 0) {
            if (current.size() == maxSamples) flush();
            const size_t count = std::min(gap, maxSamples - current.size());
            current.insert(current.end(), count, 0.0f);
            gap -= count;
        }

        const auto& samples = m_segments[i].samples;
        if (samples.size() > maxSamples - current.size()) flush();
        // A segment that fits the cap stays whole. Only oversized speech splits.
        for (size_t offset = 0; offset < samples.size();) {
            if (current.size() == maxSamples) flush();
            const size_t remaining = samples.size() - offset;
            size_t count = std::min(remaining, maxSamples - current.size());
            const size_t tail = remaining - count;
            if (tail && tail < minSplitSamples && minSplitSamples <= maxSamples / 2) {
                // Move the cut earlier so a final fragment meets the recognizer minimum.
                count = remaining - minSplitSamples;
            }
            current.insert(current.end(), samples.data() + offset, samples.data() + offset + count);
            offset += count;
            if (offset < samples.size()) flush();
        }
    }
    flush();
    m_lastSendTime = std::chrono::steady_clock::now();
    return chunks;
}

void AudioBuffer::clear() {
    m_segments.clear();
    m_totalDuration = 0.0f;
}

int AudioBuffer::getSegmentCount() const {
    return (int)m_segments.size();
}

float AudioBuffer::getTotalDuration() const {
    return m_totalDuration;
}

float AudioBuffer::getTimeSinceLastSend() const {
    auto now = std::chrono::steady_clock::now();
    return std::chrono::duration<float>(now - m_lastSendTime).count();
}

}
