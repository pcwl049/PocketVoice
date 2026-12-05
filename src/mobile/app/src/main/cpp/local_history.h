#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <mutex>
#include <span>
#include <string_view>

namespace stt {

// The caller supplies an app-private no-backup directory and captures a
// consent token when the final audio is accepted, before it enters the queue.
class LocalHistory {
public:
    using Clock = std::chrono::system_clock;
    static constexpr uint32_t sampleRate = 16000;

    bool open(const std::filesystem::path& directory, Clock::time_point now = Clock::now());
    bool setEnabled(bool enabled, Clock::time_point now = Clock::now());
    bool withdraw(const std::filesystem::path& directory);
    bool expire(Clock::time_point now = Clock::now());
    uint64_t token() const;
    bool store(uint64_t token, std::span<const float> samples, std::string_view text,
               Clock::time_point now = Clock::now());

private:
    bool withdrawLocked();
    bool purgeLocked();
    bool trimLocked(Clock::time_point now, uint64_t newSamples, uint64_t newBytes);
    std::filesystem::path m_directory;
    mutable std::mutex m_mutex;
    uint64_t m_generation = 0;
    bool m_enabled = false;
    std::atomic<uint64_t> m_captureToken{0};
};

}
