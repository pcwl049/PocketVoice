#include "audio/buffer.h"
#include "protocol.h"

#include <algorithm>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <vector>

int main(int argc, char** argv) {
    if (argc != 3) {
        std::cerr << "Expected: PCM_S16LE WINDOW_ENDS\n";
        return 2;
    }
    std::ifstream input(argv[1], std::ios::binary | std::ios::ate);
    std::ifstream plan(argv[2]);
    int64_t total;
    if (!(plan >> total) || total <= 0 || total > 57'600'000 ||
        input.tellg() != total * static_cast<int64_t>(sizeof(int16_t))) return 2;
    input.seekg(0);

    constexpr size_t cap = 128000;
    size_t index = 0;
    int64_t begin = 0;
    int64_t end;
    while (plan >> end) {
        if (end <= begin || end > total) return 2;
        std::vector<int16_t> pcm(static_cast<size_t>(end - begin));
        if (!input.read(reinterpret_cast<char*>(pcm.data()), pcm.size() * sizeof(int16_t))) return 2;
        std::vector<float> samples(pcm.size());
        std::transform(pcm.begin(), pcm.end(), samples.begin(), [](int16_t value) { return value / 32768.0f; });
        stt::AudioBuffer buffer;
        buffer.addSegment(samples.data(), samples.size(), static_cast<size_t>(begin));
        for (const auto limit : {size_t{0}, cap}) {
            std::vector<std::vector<stt::AudioSourceSpan>> spans;
            const auto chunks = buffer.getMergedAudioChunks(limit, limit ? stt::minimumRecognitionSamples : 0, &spans);
            size_t offset = 0;
            if (chunks.size() != spans.size() || (!limit && chunks.size() != 1)) return 3;
            for (size_t k = 0; k < chunks.size(); ++k) {
                const auto& chunk = chunks[k];
                if (spans[k].size() != 1 || chunk.empty() || chunk.size() > samples.size() - offset ||
                    (limit && (chunk.size() > limit ||
                               (samples.size() >= stt::minimumRecognitionSamples &&
                                chunk.size() < stt::minimumRecognitionSamples)))) return 3;
                const auto& span = spans[k][0];
                if (span.chunk_offset != 0 || span.samples != chunk.size() || span.inserted_silence ||
                    span.capture_first != static_cast<size_t>(begin) + offset ||
                    !std::equal(chunk.begin(), chunk.end(), samples.begin() + offset)) return 3;
                std::cout << index << ' ' << limit << ' ' << offset << ' ' << offset + chunk.size() << '\n';
                offset += chunk.size();
            }
            if (offset != samples.size()) return 3;
        }
        ++index;
        begin = end;
    }
    return plan.eof() && begin == total ? 0 : 2;
}
