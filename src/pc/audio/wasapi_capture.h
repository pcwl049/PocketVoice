#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace stt {

class WasapiCapture {
public:
    using SamplesCallback = std::function<void(const float* samples, size_t sampleCount)>;

    struct PacketTiming {
        uint64_t converter_epoch;
        uint64_t source_frames_before;
        uint64_t normalized_samples_before;
        uint64_t device_frame;
        uint64_t qpc_100ns;
        uint64_t generation_at_read;
        int64_t qpc_read_before;
        int64_t qpc_read_after;
        uint32_t source_rate;
        uint32_t source_frames;
        bool timestamp_valid;
        bool discontinuity;
        bool silent;
    };
    using TimedSamplesCallback = std::function<void(const float*, size_t, const PacketTiming&)>;
    using CaptureGeneration = std::function<uint64_t()>;

    struct AudioInputDevice {
        std::string id;
        std::string name;
        bool is_default = false;
    };

    enum class Mode {
        DefaultInput,
        DefaultOutputLoopback,
    };

    WasapiCapture() = default;
    ~WasapiCapture();

    WasapiCapture(const WasapiCapture&) = delete;
    WasapiCapture& operator=(const WasapiCapture&) = delete;

    bool start(SamplesCallback callback, Mode mode = Mode::DefaultInput);
    bool start(SamplesCallback callback, Mode mode, std::string deviceId);
    bool startWithPacketInfo(TimedSamplesCallback callback, CaptureGeneration generation, bool collectClock,
                             Mode mode, std::string deviceId);
    void stop();
    bool isRunning() const;
    std::string lastError() const;

    static std::vector<AudioInputDevice> listInputDevices();

private:
    bool launch(SamplesCallback callback, TimedSamplesCallback timed, CaptureGeneration generation,
                bool collectClock, Mode mode, std::string deviceId);
    void run(SamplesCallback callback, TimedSamplesCallback timed, CaptureGeneration generation,
             bool collectClock, Mode mode, std::string deviceId);
    void setLastError(const std::string& error);

    std::atomic<bool> m_running{false};
    std::thread m_thread;
    mutable std::mutex m_mutex;
    std::string m_lastError;
};

}  // namespace stt
