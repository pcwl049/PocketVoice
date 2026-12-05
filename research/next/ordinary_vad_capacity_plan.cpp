#include "audio/buffer.h"
#include "audio/vad.h"
#include "pc_logger.h"
#include "protocol.h"

#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string_view>
#include <vector>

namespace stt {
void pcLog(PcLogLevel, const char* category, std::string message) {
    std::fprintf(stderr, "%s: %s\n", category, message.c_str());
}

void pcLogf(PcLogLevel, const char* category, const char* format, ...) {
    std::fprintf(stderr, "%s: ", category);
    va_list args;
    va_start(args, format);
    std::vfprintf(stderr, format, args);
    va_end(args);
    std::fputc('\n', stderr);
}
}

int main(int argc, char** argv) {
    if (argc < 4 || argc > 6) {
        std::cerr << "Expected: FIRERED_DIR PCM_S16LE WINDOW_ENDS [128000|160000] [--trim-forced-split-padding]\n";
        return 2;
    }
    const std::string_view target = argc >= 5 ? argv[4] : "128000";
    const bool trimForcedSplit = argc == 6 && std::string_view(argv[5]) == "--trim-forced-split-padding";
    if ((target != "128000" && target != "160000") || (argc == 6 && !trimForcedSplit)) return 2;
    const size_t cap = target == "128000" ? 128000 : 160000;
    std::ifstream input(argv[2], std::ios::binary | std::ios::ate);
    std::ifstream plan(argv[3]);
    int64_t total;
    if (!(plan >> total) || total <= 0 || total > 57'600'000 ||
        input.tellg() != total * static_cast<int64_t>(sizeof(int16_t))) return 2;
    input.seekg(0);
    stt::Vad vad;
    if (!vad.init(argv[1], 0.40f, 0.90f, 0.30f, 18.0f, "firered")) return 3;

    constexpr size_t padding = 5600;
    constexpr size_t blockSize = 1600;
    constexpr size_t mergeWindow = 24000;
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
        buffer.setInterSegmentSilence(0.15f);
        size_t played = 0;
        size_t lastSend = 0;
        size_t batch = 0;
        const auto send = [&] {
            if (!buffer.hasData()) return;
            const auto merged = buffer.getMergedAudio();
            for (const auto limit : {size_t{0}, cap}) {
                std::vector<std::vector<stt::AudioSourceSpan>> spans;
                const auto chunks = buffer.getMergedAudioChunks(
                    limit, limit ? stt::minimumRecognitionSamples : 0, &spans);
                size_t offset = 0;
                for (size_t i = 0; i < chunks.size(); ++i) {
                    const auto& chunk = chunks[i];
                    if (chunk.empty() || (limit && chunk.size() > limit) || chunk.size() > merged.size() - offset ||
                        !std::equal(chunk.begin(), chunk.end(), merged.begin() + offset)) {
                        throw std::runtime_error("Capacity changed the common merged PCM");
                    }
                    std::cout << "chunk " << index << ' ' << limit << ' ' << batch;
                    size_t described = 0;
                    for (const auto& span : spans[i]) {
                        if (span.chunk_offset != described || span.samples > chunk.size() - described ||
                            (span.inserted_silence != !span.capture_first) ||
                            (span.capture_first && *span.capture_first + span.samples > samples.size())) {
                            throw std::runtime_error("Invalid source span in merged PCM");
                        }
                        std::cout << ' ' << (span.capture_first ? static_cast<int64_t>(*span.capture_first) : -1)
                                  << ' ' << span.samples;
                        described += span.samples;
                    }
                    if (described != chunk.size()) throw std::runtime_error("Incomplete source spans");
                    std::cout << '\n';
                    offset += chunk.size();
                }
                if (offset != merged.size()) throw std::runtime_error("Incomplete merged PCM");
            }
            buffer.clear();
            lastSend = played;
            ++batch;
        };
        const auto maybeSend = [&] {
            if (played - lastSend >= mergeWindow || buffer.getSegmentCount() >= 5 ||
                buffer.getTotalDuration() >= 30.0f) send();
        };
        vad.reset();
        vad.setCallbacks(nullptr, [&](const stt::SpeechSegment& segment) {
            const auto first = segment.start_sample;
            const auto stop = first + segment.samples.size();
            if (first >= stop || stop > samples.size()) throw std::runtime_error("Invalid FireRed window");
            const bool trim = trimForcedSplit && segment.samples.size() >= stt::minimumRecognitionSamples;
            const size_t preRoll = trim && segment.continues_forced_split ? 0 : padding;
            const size_t postRoll = trim && segment.ends_at_forced_split ? 0 : padding;
            const auto paddedStart = first - std::min(first, preRoll);
            const auto paddedEnd = std::min(samples.size(), stop + postRoll);
            std::cout << "window " << index << ' ' << first << ' ' << stop << ' ' << paddedStart << ' ' << paddedEnd << '\n';
            buffer.addSegment(samples.data() + paddedStart, paddedEnd - paddedStart, paddedStart);
            maybeSend();
        });
        for (size_t offset = 0; offset < samples.size(); offset += blockSize) {
            const auto count = std::min(blockSize, samples.size() - offset);
            played = offset + count;
            vad.process(samples.data() + offset, count);
            maybeSend();
        }
        vad.flush();
        send();
        const auto evaluated = vad.fireRedEvaluatedSamples();
        if (!evaluated || evaluated + 320 + samples.size() % 160 != samples.size()) return 3;
        std::cout << "coverage " << index << ' ' << samples.size() << ' ' << evaluated << '\n';
        ++index;
        begin = end;
    }
    return plan.eof() && begin == total ? 0 : 2;
}
