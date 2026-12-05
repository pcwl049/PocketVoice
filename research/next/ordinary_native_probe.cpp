#include "stt_engine.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iostream>
#include <span>
#include <unistd.h>
#include <vector>

int main(int argc, char** argv) {
    if (argc != 4) {
        std::cerr << "Expected: MODEL_DIR APK_LIB_DIR PCM_F32LE\n";
        return 2;
    }

    std::ifstream input(argv[3], std::ios::binary | std::ios::ate);
    const std::streamoff size = input.tellg();
    constexpr auto sampleBytes = static_cast<std::streamoff>(sizeof(float));
    if (size <= 0 || size % sampleBytes != 0 || size > 128000 * sampleBytes) {
        std::cerr << "Invalid probe fixture size\n";
        return 2;
    }
    std::vector<float> samples(static_cast<std::size_t>(size / sampleBytes));
    input.seekg(0);
    if (!input.read(reinterpret_cast<char*>(samples.data()), size) ||
        !std::ranges::all_of(samples, [](float sample) { return std::isfinite(sample) && std::abs(sample) <= 1; })) {
        std::cerr << "Unreadable or invalid probe PCM\n";
        return 2;
    }

    using Clock = std::chrono::steady_clock;
    const auto start = Clock::now();
    std::cout << "pid=" << getpid() << " samples=" << samples.size() << std::endl;
    stt::SttEngine engine;
    if (!engine.init(argv[1], argv[2])) {
        std::cerr << "Production engine initialization failed\n";
        return 3;
    }
    const auto ready = Clock::now();
    std::cout << "backend=" << engine.backendName()
              << " init_ms=" << std::chrono::duration_cast<std::chrono::milliseconds>(ready - start).count()
              << " max_audio_samples=" << engine.maxAudioSamples() << std::endl;

    const auto result = engine.recognize(std::span<const float>(samples));
    const auto done = Clock::now();
    if (!result || result->text.empty()) {
        std::cerr << "Production engine did not return text for the speech fixture\n";
        return 4;
    }
    std::cout << "recognize_ms=" << std::chrono::duration_cast<std::chrono::milliseconds>(done - ready).count()
              << " event=" << result->event << " emotion=" << result->emotion << '\n';
    std::cout << "text=" << result->text << std::endl;
}
