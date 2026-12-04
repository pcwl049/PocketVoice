#pragma once

#include "wasapi_capture.h"

#include <cstdio>
#include <filesystem>
#include <mutex>
#include <windows.h>

namespace stt {

// Optional numeric evidence. The normal runtime never opens this sink.
class CaptureTimingAudit {
public:
    bool open(const std::filesystem::path& path, bool loopback) {
        LARGE_INTEGER frequency{};
        if (!QueryPerformanceFrequency(&frequency) || frequency.QuadPart <= 0) return false;
        if (_wfopen_s(&m_file, path.c_str(), L"wbx") != 0) return false;
        std::setvbuf(m_file, nullptr, _IOFBF, 64 * 1024);
        return std::fprintf(m_file, "{\"type\":\"header\",\"schema_version\":2,"
                            "\"input\":\"%s\",\"qpc_frequency_hz\":%lld,\"target_rate\":16000}\n",
                            loopback ? "wasapi_loopback" : "wasapi_input",
                            static_cast<long long>(frequency.QuadPart)) > 0;
    }

    ~CaptureTimingAudit() {
        if (m_file) std::fclose(m_file);
    }

    bool enabled() const { return m_file != nullptr; }

    void packet(uint64_t stream, uint64_t generation, bool admitted, size_t appFirst, size_t outputCount,
                const WasapiCapture::PacketTiming& timing) {
        std::lock_guard lock(m_mutex);
        std::fprintf(m_file,
            "{\"type\":\"packet\",\"stream\":%llu,\"generation\":%llu,\"converter_epoch\":%llu,\"admitted\":%d,"
            "\"app_first\":%zu,\"samples\":%zu,\"source_first\":%llu,\"normalized_first\":%llu,"
            "\"device_frame\":%llu,\"qpc_100ns\":%llu,\"source_rate\":%u,\"source_frames\":%u,"
            "\"generation_at_read\":%llu,\"qpc_read_before\":%lld,\"qpc_read_after\":%lld,"
            "\"timestamp_valid\":%d,\"discontinuity\":%d,\"silent\":%d}\n",
            number(stream), number(generation), number(timing.converter_epoch), admitted, appFirst, outputCount,
            number(timing.source_frames_before), number(timing.normalized_samples_before),
            number(timing.device_frame), number(timing.qpc_100ns), timing.source_rate, timing.source_frames,
            number(timing.generation_at_read), static_cast<long long>(timing.qpc_read_before),
            static_cast<long long>(timing.qpc_read_after),
            timing.timestamp_valid, timing.discontinuity, timing.silent);
    }

    void stage(const char* event, uint32_t segment) {
        LARGE_INTEGER counter{};
        if (!QueryPerformanceCounter(&counter)) return;
        std::lock_guard lock(m_mutex);
        std::fprintf(m_file, "{\"type\":\"stage\",\"event\":\"%s\",\"segment\":%u,\"qpc_ticks\":%lld}\n",
                     event, segment, static_cast<long long>(counter.QuadPart));
    }

    void vadWindow(uint64_t generation, size_t speechStart, size_t speechEnd,
                   size_t paddedStart, size_t paddedEnd) {
        std::lock_guard lock(m_mutex);
        std::fprintf(m_file, "{\"type\":\"vad_window\",\"generation\":%llu,"
                     "\"speech_first\":%zu,\"speech_end\":%zu,\"padded_first\":%zu,\"padded_end\":%zu}\n",
                     number(generation), speechStart, speechEnd, paddedStart, paddedEnd);
    }

    bool finish(bool captureOk) {
        std::lock_guard lock(m_mutex);
        if (std::ferror(m_file)) return false;
        const bool wrote = std::fprintf(m_file, "{\"type\":\"end\",\"capture_ok\":%d}\n", captureOk) > 0;
        const bool flushed = std::fflush(m_file) == 0;
        return wrote && flushed;
    }

private:
    static unsigned long long number(uint64_t value) { return static_cast<unsigned long long>(value); }

    std::FILE* m_file = nullptr;
    std::mutex m_mutex;
};

}  // namespace stt
