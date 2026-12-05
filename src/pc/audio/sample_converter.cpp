#include "sample_converter.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <limits>

namespace stt {

namespace {

constexpr uint64_t kTargetSampleRate = 16000;

static unsigned containerBytes(AudioSampleType type) {
    switch (type) {
    case AudioSampleType::Pcm16: return 2;
    case AudioSampleType::Pcm24: return 3;
    case AudioSampleType::Pcm32:
    case AudioSampleType::Float32: return 4;
    }
    return 0;
}

static float readSample(const uint8_t* bytes, AudioSampleType type, unsigned width, unsigned bits) {
    if (type == AudioSampleType::Float32) {
        float value = 0.0f;
        std::memcpy(&value, bytes, sizeof(value));
        return value;
    }
    uint32_t raw = 0;
    for (unsigned i = 0; i < width; ++i) raw |= uint32_t(bytes[i]) << (8 * i);
    raw >>= 8 * width - bits; // WAVEFORMATEXTENSIBLE PCM is left-aligned.
    const int64_t sign = int64_t{1} << (bits - 1);
    const int64_t value = raw >= sign ? int64_t(raw) - (sign * 2) : raw;
    return static_cast<float>(value) / static_cast<float>(sign);
}

static void appendMono(std::vector<float>& mono, const uint8_t* data, size_t frames, const AudioFormat& format) {
    if (!data) {
        mono.resize(mono.size() + frames, 0.0f);
        return;
    }
    const unsigned width = containerBytes(format.sample_type);
    const unsigned bits = format.valid_bits ? format.valid_bits : 8 * width;
    mono.reserve(mono.size() + frames);
    for (size_t frame = 0; frame < frames; ++frame) {
        float sum = 0.0f;
        for (int channel = 0; channel < format.channels; ++channel, data += width)
            sum += readSample(data, format.sample_type, width, bits);
        mono.push_back(std::max(-1.0f, std::min(1.0f, sum / float(format.channels))));
    }
}

}  // namespace

size_t AudioFormat::bytesPerFrame() const {
    const unsigned width = containerBytes(sample_type);
    if (!width || channels <= 0 || valid_bits > 8 * width ||
        (sample_type == AudioSampleType::Float32 && valid_bits && valid_bits != 32) ||
        static_cast<size_t>(channels) > std::numeric_limits<size_t>::max() / width) return 0;
    return width * static_cast<size_t>(channels);
}

std::vector<float> AudioStreamConverter::append(const uint8_t* data, size_t byteCount) {
    const size_t stride = m_format.bytesPerFrame();
    if (!stride || m_format.sample_rate <= 0 || !byteCount || byteCount % stride) return {};
    const size_t frames = byteCount / stride;
    const uint64_t rate = static_cast<uint64_t>(m_format.sample_rate);
    std::vector<float> out;
    if (rate == kTargetSampleRate) {
        appendMono(out, data, frames, m_format);
        return out;
    }
    appendMono(m_mono, data, frames, m_format);
    m_count_remainder += frames * kTargetSampleRate;
    m_samples_due += m_count_remainder / rate;
    m_count_remainder %= rate;
    out.reserve(static_cast<size_t>(m_samples_due));
    while (m_samples_due) {
        const auto index = static_cast<size_t>(m_source_phase / kTargetSampleRate);
        const auto fraction = m_source_phase % kTargetSampleRate;
        if (index >= m_mono.size() || (fraction && index + 1 >= m_mono.size())) break;
        if (fraction) {
            const double frac = double(fraction) / double(kTargetSampleRate);
            out.push_back(float((1.0 - frac) * m_mono[index] + frac * m_mono[index + 1]));
        } else {
            out.push_back(m_mono[index]);
        }
        m_source_phase += rate;
        --m_samples_due;
    }
    // Keep the samples needed by the next interpolation, even across one-frame packets.
    const auto consumed = std::min<size_t>(m_mono.size(), static_cast<size_t>(m_source_phase / kTargetSampleRate));
    m_mono.erase(m_mono.begin(), m_mono.begin() + consumed);
    m_source_phase -= consumed * kTargetSampleRate;
    return out;
}

std::vector<float> convertTo16kMonoFloat(const uint8_t* data, size_t byteCount, const AudioFormat& format) {
    const size_t stride = format.bytesPerFrame();
    if (!data || !stride || format.sample_rate <= 0) return {};
    std::vector<float> mono;
    appendMono(mono, data, byteCount / stride, format);
    if (mono.empty() || format.sample_rate == kTargetSampleRate) return mono;
    const double ratio = double(format.sample_rate) / double(kTargetSampleRate);
    const size_t outCount = static_cast<size_t>(std::floor(double(mono.size()) / ratio));
    std::vector<float> out;
    out.reserve(outCount);
    for (size_t i = 0; i < outCount; ++i) {
        const double sourcePos = double(i) * ratio;
        const size_t index = static_cast<size_t>(sourcePos);
        const double frac = sourcePos - double(index);
        if (index + 1 >= mono.size()) {
            out.push_back(mono[index]);
        } else {
            out.push_back(float((1.0 - frac) * mono[index] + frac * mono[index + 1]));
        }
    }
    return out;
}

}  // namespace stt
