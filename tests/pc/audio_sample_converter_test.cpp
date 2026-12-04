#include "audio/sample_converter.h"

#include <cassert>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <vector>

static bool near(float a, float b) {
    return std::fabs(a - b) < 0.0001f;
}

int main() {
    stt::AudioFormat stereo48kPcm16;
    stereo48kPcm16.sample_rate = 48000;
    stereo48kPcm16.channels = 2;
    stereo48kPcm16.sample_type = stt::AudioSampleType::Pcm16;

    const std::vector<int16_t> pcm16{
        32767, 32767,
        0, 0,
        -32768, -32768,
        16384, 16384,
        0, 0,
        -16384, -16384,
    };

    auto converted = stt::convertTo16kMonoFloat(
        reinterpret_cast<const uint8_t*>(pcm16.data()),
        pcm16.size() * sizeof(int16_t),
        stereo48kPcm16);

    assert(converted.size() == 2);
    assert(near(converted[0], 32767.0f / 32768.0f));
    assert(near(converted[1], 16384.0f / 32768.0f));

    stt::AudioFormat mono16kFloat;
    mono16kFloat.sample_rate = 16000;
    mono16kFloat.channels = 1;
    mono16kFloat.sample_type = stt::AudioSampleType::Float32;

    const std::vector<float> floats{0.25f, -0.5f, 1.5f};
    converted = stt::convertTo16kMonoFloat(
        reinterpret_cast<const uint8_t*>(floats.data()),
        floats.size() * sizeof(float),
        mono16kFloat);

    assert(converted.size() == 3);
    assert(near(converted[0], 0.25f));
    assert(near(converted[1], -0.5f));
    assert(near(converted[2], 1.0f));

    // Packed LE 24-bit: stereo -1/+.5, then zero/+.25. Verify stride as well as sign.
    const std::vector<uint8_t> packed24{0,0,0x80, 0,0,0x40, 0,0,0, 0,0,0x20};
    const stt::AudioFormat pcm24{16000, 2, stt::AudioSampleType::Pcm24, 24};
    assert(pcm24.bytesPerFrame() == 6);
    converted = stt::convertTo16kMonoFloat(packed24.data(), packed24.size(), pcm24);
    assert(converted.size() == 2 && near(converted[0], -0.25f) && near(converted[1], 0.125f));

    // 24 valid bits in a 32-bit container: low padding bits are ignored.
    const std::vector<uint8_t> left24{0xff,0,0,0x80, 0x7f,0xff,0xff,0x7f, 0xff,0,0,0};
    const stt::AudioFormat valid24{16000, 1, stt::AudioSampleType::Pcm32, 24};
    assert(valid24.bytesPerFrame() == 4);
    converted = stt::convertTo16kMonoFloat(left24.data(), left24.size(), valid24);
    assert(converted.size() == 3 && converted[0] == -1.0f && converted[1] < 1.0f && converted[2] == 0.0f);

    const std::vector<uint8_t> pcm32Data{0,0,0,0x80, 0,0,0,0x40, 0,0,0,0xc0};
    const stt::AudioFormat pcm32{16000, 1, stt::AudioSampleType::Pcm32, 32};
    converted = stt::convertTo16kMonoFloat(pcm32Data.data(), pcm32Data.size(), pcm32);
    assert((converted == std::vector<float>{-1.0f, 0.5f, -0.5f}));
    const stt::AudioFormat invalidBits{16000, 1, stt::AudioSampleType::Pcm16, 17};
    assert(invalidBits.bytesPerFrame() == 0);
    assert(stt::convertTo16kMonoFloat(pcm32Data.data(), pcm32Data.size(), invalidBits).empty());
    stt::AudioStreamConverter incomplete(pcm32);
    assert(incomplete.append(pcm32Data.data(), 3).empty());

    for (const int rate : {44100, 48000}) {
        const stt::AudioFormat format{rate, 1, stt::AudioSampleType::Float32};
        std::vector<float> input(980);
        for (size_t i = 0; i < input.size(); ++i) input[i] = float(i % 41) / 40.0f - 0.5f;
        // Silent packet after a fractional boundary must advance phase like actual zeros.
        for (size_t i = 128; i < 145; ++i) input[i] = 0.0f;
        const auto* data = reinterpret_cast<const uint8_t*>(input.data());
        const auto whole = stt::convertTo16kMonoFloat(data, input.size() * sizeof(float), format);
        assert(whole.size() == (rate == 44100 ? 355 : 326));
        std::vector<float> split;
        stt::AudioStreamConverter stream(format);
        size_t offset = 0;
        for (const size_t packet : {1, 127, 17, 5, 480, 28, 3, 319}) {
            const auto out = stream.append(offset == 128 ? nullptr : data + offset * sizeof(float), packet * sizeof(float));
            split.insert(split.end(), out.begin(), out.end());
            offset += packet;
        }
        assert(split.size() == whole.size());
        for (size_t i = 0; i < split.size(); ++i) assert(near(split[i], whole[i]));
        stt::AudioStreamConverter singleFrame(format);
        split.clear();
        for (size_t i = 0; i < input.size(); ++i) {
            const auto out = singleFrame.append(data + i * sizeof(float), sizeof(float));
            split.insert(split.end(), out.begin(), out.end());
        }
        assert(split.size() == whole.size());
        for (size_t i = 0; i < split.size(); ++i) assert(near(split[i], whole[i]));
    }

    puts("audio_sample_converter tests passed");
    return 0;
}
