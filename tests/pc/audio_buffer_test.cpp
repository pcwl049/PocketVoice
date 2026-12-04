#include "audio/buffer.h"

#include <cassert>
#include <cmath>
#include <cstdio>

int main() {
    stt::AudioBuffer buffer;
    buffer.setInterSegmentSilence(0.1f);

    const float first[] = {0.1f, 0.2f, 0.3f};
    const float second[] = {-0.1f, -0.2f};

    buffer.addSegment(first, 3);
    buffer.addSegment(second, 2);
    const auto queued = std::chrono::steady_clock::now();
    assert(!buffer.shouldSend(queued));
    assert(buffer.shouldSend(queued + std::chrono::seconds(2)));

    auto merged = buffer.getMergedAudio();
    assert(merged.size() == 3 + 1600 + 2);
    assert(std::fabs(merged[0] - 0.1f) < 0.0001f);
    assert(std::fabs(merged[2] - 0.3f) < 0.0001f);
    for (size_t i = 3; i < 1603; ++i) {
        assert(merged[i] == 0.0f);
    }
    assert(std::fabs(merged[1603] + 0.1f) < 0.0001f);
    assert(std::fabs(merged[1604] + 0.2f) < 0.0001f);
    buffer.clear();
    assert(!buffer.shouldSend(queued + std::chrono::seconds(2)));

    assert(buffer.getMergedAudioChunks(4).empty());

    // Prefer preserving an original speech segment instead of filling a chunk.
    buffer.setInterSegmentSilence(0.0f);
    buffer.addSegment(first, 3);
    buffer.addSegment(second, 2);
    buffer.addSegment(first, 1);
    const auto boundaryChunks = buffer.getMergedAudioChunks(4);
    assert((boundaryChunks == std::vector<std::vector<float>>{
        {first[0], first[1], first[2]}, {second[0], second[1], first[0]}
    }));
    const auto unlimited = buffer.getMergedAudioChunks(0);
    assert(unlimited.size() == 1 && unlimited.front() == buffer.getMergedAudio());
    assert(buffer.getSegmentCount() == 3);
    buffer.clear();

    // Oversized speech and a gap larger than the cap preserve exact PCM order.
    const float longSegment[] = {1, 2, 3, 4, 5, 6, 7};
    buffer.setInterSegmentSilence(5.5f / 16000.0f);
    buffer.addSegment(longSegment, 7);
    buffer.addSegment(second, 2);
    const auto split = buffer.getMergedAudioChunks(3);
    assert((split == std::vector<std::vector<float>>{
        {1, 2, 3}, {4, 5, 6}, {7, 0, 0}, {0, 0, 0}, {second[0], second[1]}
    }));
    for (size_t cap = 1; cap <= 16; ++cap) {
        std::vector<float> concatenated;
        for (const auto& chunk : buffer.getMergedAudioChunks(cap)) {
            assert(!chunk.empty() && chunk.size() <= cap);
            concatenated.insert(concatenated.end(), chunk.begin(), chunk.end());
        }
        assert(concatenated == buffer.getMergedAudio());
    }

    buffer.clear();
    const float overlap[] = {3, 4, 5, 6};
    const float contained[] = {4, 5};
    const float touching[] = {7, 8};
    const float afterGap[] = {9, 10};
    buffer.addSegment(longSegment, 4, 100, 1);
    buffer.addSegment(overlap, 4, 102, 2);
    buffer.addSegment(contained, 2, 103, 3);
    buffer.addSegment(touching, 2, 106, 4);
    buffer.addSegment(afterGap, 2, 120, 5);
    const std::vector<float> deduped{1, 2, 3, 4, 5, 6, 7, 8, 0, 0, 0, 0, 0, 9, 10};
    assert(buffer.getSegmentCount() == 4 && buffer.getMergedAudio() == deduped);
    assert(buffer.getMergedAudioChunks(0) == std::vector<std::vector<float>>{deduped});
    const auto limited = buffer.getMergedAudioChunks(4);
    assert((limited == std::vector<std::vector<float>>{{1, 2, 3, 4}, {5, 6, 7, 8}, {0, 0, 0, 0}, {0, 9, 10}}));
    std::vector<float> captured(122);
    for (size_t i = 0; i < 8; ++i) captured[100 + i] = float(i + 1);
    captured[120] = 9;
    captured[121] = 10;
    std::vector<std::vector<stt::AudioSourceSpan>> sources;
    for (size_t cap = 0; cap <= 12; ++cap) {
        const auto audited = buffer.getMergedAudioChunks(cap, 3, &sources);
        assert(audited == buffer.getMergedAudioChunks(cap, 3));
        assert(audited.size() == sources.size());
        for (size_t i = 0; i < audited.size(); ++i) {
            std::vector<float> reconstructed;
            for (const auto& span : sources[i]) {
                assert(span.chunk_offset == reconstructed.size() && span.samples > 0);
                if (span.inserted_silence) {
                    assert(!span.capture_first && span.source_window == 0);
                    reconstructed.insert(reconstructed.end(), span.samples, 0.f);
                } else {
                    assert(span.capture_first && *span.capture_first + span.samples <= captured.size());
                    const auto first = *span.capture_first;
                    assert(span.source_window == (first < 104 ? 1 : first < 106 ? 2 : first < 108 ? 4 : 5));
                    reconstructed.insert(reconstructed.end(), captured.begin() + *span.capture_first,
                                         captured.begin() + *span.capture_first + span.samples);
                }
            }
            assert(reconstructed == audited[i]);
        }
    }
    buffer.clear();
    buffer.addSegment(touching, 2, 106);
    assert(buffer.getMergedAudio() == (std::vector<float>{7, 8}));

    buffer.clear();
    buffer.setInterSegmentSilence(0.0f);
    std::vector<float> longSpeech(99999 + 23, 0.2f);
    longSpeech.back() = -0.5f;
    buffer.addSegment(longSpeech.data(), longSpeech.size(), 0);
    assert(buffer.getMergedAudioChunks(99999).back().size() == 23);
    auto protectedTail = buffer.getMergedAudioChunks(99999, 4800, &sources);
    assert(protectedTail.size() == 2 && protectedTail[1].size() == 4800);
    assert(sources[0].size() == 1 && sources[0][0].capture_first == 0);
    assert(sources[1].size() == 1 && sources[1][0].capture_first == protectedTail[0].size()
           && sources[1][0].samples == 4800);
    protectedTail[0].insert(protectedTail[0].end(), protectedTail[1].begin(), protectedTail[1].end());
    assert(protectedTail[0] == longSpeech);

    buffer.clear();
    std::vector<float> hardCapSpeech(2 * 128000 + 480, 0.2f);
    hardCapSpeech.back() = -0.5f;
    buffer.addSegment(hardCapSpeech.data(), hardCapSpeech.size());
    const auto hardCap = buffer.getMergedAudioChunks(128000, 4800, &sources);
    assert(hardCap.size() == 3 && hardCap[0].size() == 128000 &&
           hardCap[1].size() == 123680 && hardCap[2].size() == 4800);
    std::vector<float> hardCapPcm;
    for (const auto& chunk : hardCap) hardCapPcm.insert(hardCapPcm.end(), chunk.begin(), chunk.end());
    assert(hardCapPcm == hardCapSpeech);
    assert(!sources[0][0].capture_first && !sources[0][0].inserted_silence);
    buffer.clear();
    assert(buffer.getMergedAudioChunks(128000, 4800, &sources).empty() && sources.empty());

    puts("audio_buffer tests passed");
    return 0;
}
