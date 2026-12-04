#include "stt_engine.h"

#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <span>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>
#include <vector>

namespace {

constexpr int64_t NanosecondsPerSecond = 1'000'000'000;
constexpr int64_t NanosecondsPerSample = NanosecondsPerSecond / 16000;
constexpr int64_t MaxSamples = 128000;

struct Window {
    int64_t begin;
    int64_t end;
};

int64_t bootTimeNs() {
    timespec time{};
    if (clock_gettime(CLOCK_BOOTTIME, &time) != 0) return -1;
    return time.tv_sec * NanosecondsPerSecond + time.tv_nsec;
}

bool waitUntil(int64_t deadline) {
    const timespec time{deadline / NanosecondsPerSecond, deadline % NanosecondsPerSecond};
    int status;
    do {
        status = clock_nanosleep(CLOCK_BOOTTIME, TIMER_ABSTIME, &time, nullptr);
    } while (status == EINTR);
    return status == 0;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc != 5) {
        std::cerr << "Expected: MODEL_DIR APK_LIB_DIR PCM_S16LE WINDOW_PLAN\n";
        return 2;
    }

    std::ifstream plan(argv[4]);
    int64_t totalSamples;
    if (!(plan >> totalSamples) || totalSamples <= 0 || totalSamples > 57'600'000) return 2;
    std::vector<Window> windows;
    Window window{};
    int64_t previousEnd = 0;
    while (plan >> window.begin) {
        if (!(plan >> window.end) || window.begin < previousEnd || window.end < window.begin ||
            window.end > totalSamples || window.end - window.begin < 4800 ||
            window.end - window.begin > MaxSamples) return 2;
        windows.push_back(window);
        previousEnd = window.end;
    }
    if (!plan.eof() || windows.empty()) return 2;

    std::ifstream input(argv[3], std::ios::binary | std::ios::ate);
    if (input.tellg() != totalSamples * static_cast<int64_t>(sizeof(int16_t))) return 2;
    std::vector<int16_t> pcm(MaxSamples);
    std::vector<float> samples(MaxSamples);

    const auto startup = bootTimeNs();
    if (startup < 0) return 3;
    std::cout << "pid=" << getpid() << " planned_samples=" << totalSamples
              << " planned_requests=" << windows.size() << std::endl;
    stt::SttEngine engine;
    if (!engine.init(argv[1], argv[2]) || engine.backendName() != "sensevoice_qnn") return 3;
    const auto origin = bootTimeNs();
    if (origin < 0) return 3;
    std::cout << "backend=" << engine.backendName() << " origin_ns=" << origin
              << " init_ns=" << origin - startup << std::endl;

    std::size_t failures = 0;
    std::size_t nonempty = 0;
    for (std::size_t i = 0; i < windows.size(); ++i) {
        const auto [begin, end] = windows[i];
        const std::streamsize count = end - begin;
        input.seekg(begin * static_cast<int64_t>(sizeof(int16_t)));
        if (!input.read(reinterpret_cast<char*>(pcm.data()), count * sizeof(int16_t))) return 2;
        std::transform(pcm.begin(), pcm.begin() + count, samples.begin(),
                       [](int16_t value) { return value / 32768.0f; });
        const auto deadline = origin + end * NanosecondsPerSample;
        if (!waitUntil(deadline)) return 3;
        const auto start = bootTimeNs();
        const auto result = engine.recognize(std::span<const float>(samples.data(), count));
        const auto finish = bootTimeNs();
        if (start < deadline || finish < start) return 3;
        const bool hasText = result && !result->text.empty();
        failures += !result;
        nonempty += hasText;
        rusage resources{};
        if (getrusage(RUSAGE_SELF, &resources) != 0) return 3;
        std::cout << "request=" << i << " begin=" << begin << " end=" << end
                  << " deadline_ns=" << deadline << " start_ns=" << start << " finish_ns=" << finish
                  << " ok=" << bool(result) << " nonempty=" << hasText
                  << " peak_rss_kib=" << resources.ru_maxrss << std::endl;
    }

    if (!waitUntil(origin + totalSamples * NanosecondsPerSample)) return 3;
    const auto finish = bootTimeNs();
    std::cout << "complete=" << windows.size() << " failures=" << failures << " nonempty=" << nonempty
              << " elapsed_ns=" << finish - origin << std::endl;
    return failures || !nonempty ? 4 : 0;
}
