#include "stt_engine.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <span>
#include <string_view>
#include <unistd.h>
#include <vector>

namespace {
constexpr int64_t MaxSamples = 512000;

void writeHex(std::string_view text) {
    constexpr std::string_view digits = "0123456789abcdef";
    for (const unsigned char byte : text) {
        std::cout << digits[byte >> 4] << digits[byte & 15];
    }
}
}

int main(int argc, char** argv) {
    if (argc != 5) {
        std::cerr << "Expected: MODEL_DIR APK_LIB_DIR PCM_S16LE WINDOW_PLAN\n";
        return 2;
    }
    std::ifstream plan(argv[4]);
    int64_t total = 0;
    if (!(plan >> total) || total <= 0 || total > 57'600'000) return 2;
    std::ifstream input(argv[3], std::ios::binary | std::ios::ate);
    if (input.tellg() != total * static_cast<int64_t>(sizeof(int16_t))) return 2;
    input.seekg(0);
    std::vector<int16_t> pcm(MaxSamples);
    std::vector<float> samples(MaxSamples);

    using Clock = std::chrono::steady_clock;
    const auto start = Clock::now();
    std::cout << "pid=" << getpid() << " planned_samples=" << total << std::endl;
    stt::SttEngine engine;
    if (!engine.init(argv[1], argv[2]) || engine.backendName() != "sensevoice_qnn") return 3;
    const auto ready = Clock::now();
    std::cout << "backend=" << engine.backendName()
              << " init_us=" << std::chrono::duration_cast<std::chrono::microseconds>(ready - start).count()
              << std::endl;

    int64_t begin = 0;
    int64_t end = 0;
    size_t index = 0;
    while (plan >> end) {
        const int64_t count = end - begin;
        if (count <= 0 || count > MaxSamples || end > total) return 2;
        if (!input.read(reinterpret_cast<char*>(pcm.data()), count * sizeof(int16_t))) return 2;
        std::transform(pcm.begin(), pcm.begin() + count, samples.begin(),
                       [](int16_t value) { return value / 32768.0f; });
        const auto decodeStart = Clock::now();
        const auto result = engine.recognize(std::span<const float>(samples.data(), count));
        const auto decodeUs = std::chrono::duration_cast<std::chrono::microseconds>(Clock::now() - decodeStart).count();
        std::cout << "request=" << index++ << " end=" << end << " ok=" << bool(result) << " decode_us=" << decodeUs;
        if (result) {
            std::cout << " event=" << result->event << " emotion=" << result->emotion << " hex=";
            writeHex(result->text);
        }
        std::cout << std::endl;
        begin = end;
    }
    if (!plan.eof() || begin != total) return 2;
    std::cout << "complete=" << index << std::endl;
}
