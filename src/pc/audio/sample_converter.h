#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace stt {

enum class AudioSampleType {
    Pcm16,
    Float32,
    Pcm24,
    Pcm32,
};

struct AudioFormat {
    int sample_rate = 0;
    int channels = 0;
    AudioSampleType sample_type = AudioSampleType::Float32;
    unsigned valid_bits = 0; // Zero means all container bits are valid.
    size_t bytesPerFrame() const;
};

class AudioStreamConverter {
public:
    explicit AudioStreamConverter(AudioFormat format) : m_format(format) {}
    // A null packet with a nonzero length represents WASAPI silent frames.
    std::vector<float> append(const uint8_t* data, size_t byteCount);

private:
    AudioFormat m_format;
    std::vector<float> m_mono;
    uint64_t m_source_phase = 0; // Relative source position, in 1/16000-frame units.
    uint64_t m_count_remainder = 0;
    uint64_t m_samples_due = 0;
};

std::vector<float> convertTo16kMonoFloat(const uint8_t* data, size_t byteCount, const AudioFormat& format);

}  // namespace stt
