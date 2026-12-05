#pragma once

#include "buffer.h"
#include "wasapi_capture.h"

#include <array>
#include <cstdio>
#include <filesystem>
#include <limits>
#include <mutex>
#include <span>
#include <string_view>
#include <windows.h>
#include <bcrypt.h>
#include <psapi.h>

#pragma comment(lib, "bcrypt.lib")

namespace stt {

// Optional numeric evidence. The normal runtime never opens this sink.
class CaptureTimingAudit {
public:
    bool open(const std::filesystem::path& path, bool loopback, bool contentHashes, bool realtimeReplay) {
        LARGE_INTEGER frequency{};
        if (!QueryPerformanceFrequency(&frequency) || frequency.QuadPart <= 0) return false;
        if (contentHashes && BCryptOpenAlgorithmProvider(&m_sha, BCRYPT_SHA256_ALGORITHM, nullptr, 0) != 0) return false;
        if (_wfopen_s(&m_file, path.c_str(), L"wbx") != 0) return false;
        m_audioProvenance = !realtimeReplay;
        m_replaySpans = realtimeReplay && contentHashes;
        std::setvbuf(m_file, nullptr, _IOFBF, 64 * 1024);
        return std::fprintf(m_file, "{\"type\":\"header\",\"schema_version\":3,"
                            "\"input\":\"%s\",\"qpc_frequency_hz\":%lld,\"target_rate\":16000,\"content_hashes\":%d,"
                            "\"audio_provenance\":%d,\"replay_spans\":%d}\n",
                            realtimeReplay ? "realtime_wav" : loopback ? "wasapi_loopback" : "wasapi_input",
                            static_cast<long long>(frequency.QuadPart), contentHashes, m_audioProvenance, m_replaySpans) > 0;
    }

    ~CaptureTimingAudit() {
        if (m_file) std::fclose(m_file);
        if (m_sha) BCryptCloseAlgorithmProvider(m_sha, 0);
    }

    bool enabled() const { return m_file != nullptr; }
    bool contentHashes() const { return m_sha != nullptr; }
    bool sourceSpans() const { return enabled() && (m_audioProvenance || m_replaySpans); }

    bool replayOpened() {
        m_replayResourceOpened = replayMemory("opening");
        return m_replayResourceOpened;
    }

    void replaySource(std::span<const uint8_t> bytes, size_t samples) {
        std::lock_guard lock(m_mutex);
        const auto hash = sha256(bytes);
        std::fprintf(m_file, "{\"type\":\"replay_source\",\"samples\":%zu,\"wav_sha256\":\"%s\"}\n",
                     samples, hash.data());
    }

    void replayProgress(size_t samples) {
        LARGE_INTEGER time{};
        if (!QueryPerformanceCounter(&time)) return;
        std::lock_guard lock(m_mutex);
        std::fprintf(m_file, "{\"type\":\"replay_progress\",\"samples\":%zu,\"qpc_ticks\":%lld}\n",
                     samples, static_cast<long long>(time.QuadPart));
    }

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

    void audioFlow(const char* event, uint64_t connection, uint32_t segment, size_t samples) {
        LARGE_INTEGER time{};
        if (!QueryPerformanceCounter(&time)) return;
        std::lock_guard lock(m_mutex);
        std::fprintf(m_file, "{\"type\":\"audio_flow\",\"event\":\"%s\",\"connection\":%llu,"
                     "\"segment\":%u,\"samples\":%zu,\"qpc_ticks\":%lld}\n",
                     event, number(connection), segment, samples, static_cast<long long>(time.QuadPart));
    }

    void audioPlan(uint32_t segment, uint64_t generation, std::span<const float> pcm,
                   std::span<const AudioSourceSpan> spans) {
        LARGE_INTEGER time{};
        if (!QueryPerformanceCounter(&time)) return;
        std::lock_guard lock(m_mutex);
        // These are the same little-endian float bytes used by the PC wire format.
        const auto hash = sha256({reinterpret_cast<const uint8_t*>(pcm.data()), pcm.size_bytes()});
        std::fprintf(m_file, "{\"type\":\"%s\",\"generation\":%llu,\"segment\":%u,"
                     "\"samples\":%zu,\"pcm_sha256\":\"%s\",\"qpc_ticks\":%lld,\"spans\":[",
                     m_replaySpans ? "replay_audio_plan" : "audio_plan", number(generation), segment,
                     pcm.size(), hash.data(), static_cast<long long>(time.QuadPart));
        const char* delimiter = "";
        for (const auto& span : spans) {
            const char* source = m_replaySpans ? "wav" : "capture";
            const char* kind = span.inserted_silence ? "silence" : span.capture_first ? source : "unmapped";
            std::fprintf(m_file, "%s{\"kind\":\"%s\",\"chunk_offset\":%zu,\"samples\":%zu",
                         delimiter, kind, span.chunk_offset, span.samples);
            if (span.capture_first) std::fprintf(m_file, ",\"%s_first\":%zu,\"window_id\":%llu",
                                                  source, *span.capture_first, number(span.source_window));
            std::fputs("}", m_file);
            delimiter = ",";
        }
        std::fputs("]}\n", m_file);
    }

    void stableText(uint32_t segment, std::string_view text) {
        LARGE_INTEGER time{};
        if (!QueryPerformanceCounter(&time)) return;
        std::lock_guard lock(m_mutex);
        const auto value = sha256({reinterpret_cast<const uint8_t*>(text.data()), text.size()});
        std::fprintf(m_file, "{\"type\":\"stable_text\",\"segment\":%u,\"bytes\":%zu,"
                     "\"text_sha256\":\"%s\",\"qpc_ticks\":%lld}\n",
                     segment, text.size(), value.data(), static_cast<long long>(time.QuadPart));
    }

    void fragment(const char* event, uint64_t id, uint32_t segment, uint64_t paired,
                  std::span<const uint8_t> planned = {}) {
        LARGE_INTEGER time{};
        if (!QueryPerformanceCounter(&time)) return;
        std::lock_guard lock(m_mutex);
        const auto hash = planned.empty() ? std::array<char, 65>{} : sha256(planned);
        std::fprintf(m_file, "{\"type\":\"fragment\",\"event\":\"%s\",\"id\":%llu,\"segment\":%u,"
                     "\"paired_id\":%llu,\"packet_sha256\":\"%s\",\"qpc_ticks\":%lld}\n",
                     event, number(id), segment, number(paired), hash.data(), static_cast<long long>(time.QuadPart));
    }

    void datagram(uint64_t id, uint32_t segment, uint64_t paired, std::span<const uint8_t> packet, bool sent) {
        LARGE_INTEGER time{};
        if (!QueryPerformanceCounter(&time)) return;
        std::lock_guard lock(m_mutex);
        const auto hash = sha256(packet);
        std::fprintf(m_file, "{\"type\":\"datagram\",\"send_id\":%llu,\"id\":%llu,\"segment\":%u,"
                     "\"paired_id\":%llu,\"sent\":%d,\"bytes\":%zu,\"packet_sha256\":\"%s\","
                     "\"qpc_ticks\":%lld}\n",
                     number(++m_datagrams), number(id), segment, number(paired), sent, packet.size(),
                     hash.data(), static_cast<long long>(time.QuadPart));
    }

    uint64_t vadWindow(uint64_t generation, size_t speechStart, size_t speechEnd,
                       size_t paddedStart, size_t paddedEnd) {
        std::lock_guard lock(m_mutex);
        const auto window = ++m_vadWindows;
        std::fprintf(m_file, "{\"type\":\"%s\",\"generation\":%llu,\"window_id\":%llu,"
                     "\"speech_first\":%zu,\"speech_end\":%zu,\"padded_first\":%zu,\"padded_end\":%zu}\n",
                     m_replaySpans ? "replay_vad_window" : "vad_window", number(generation), number(window),
                     speechStart, speechEnd, paddedStart, paddedEnd);
        return window;
    }

    bool finish(bool captureOk) {
        const bool resourceOk = !m_replayResourceOpened || replayMemory("closing");
        std::lock_guard lock(m_mutex);
        if (m_hashFailed || std::ferror(m_file)) return false;
        const bool wrote = std::fprintf(m_file, "{\"type\":\"end\",\"capture_ok\":%d}\n", captureOk && resourceOk) > 0;
        const bool flushed = std::fflush(m_file) == 0;
        return resourceOk && wrote && flushed;
    }

private:
    bool replayMemory(const char* phase) {
        PROCESS_MEMORY_COUNTERS counters{};
        counters.cb = sizeof(counters);
        LARGE_INTEGER before{}, after{};
        if (!QueryPerformanceCounter(&before)
            || !GetProcessMemoryInfo(GetCurrentProcess(), &counters, sizeof(counters))
            || !QueryPerformanceCounter(&after)
            || counters.WorkingSetSize == 0 || counters.PeakWorkingSetSize < counters.WorkingSetSize) return false;
        std::lock_guard lock(m_mutex);
        return std::fprintf(m_file, "{\"type\":\"replay_resource\",\"phase\":\"%s\","
                            "\"qpc_before\":%lld,\"qpc_after\":%lld,\"pc_working_set_bytes\":%zu,"
                            "\"pc_peak_working_set_bytes\":%zu}\n",
                            phase, before.QuadPart, after.QuadPart, counters.WorkingSetSize,
                            counters.PeakWorkingSetSize) > 0;
    }

    static unsigned long long number(uint64_t value) { return static_cast<unsigned long long>(value); }

    std::array<char, 65> sha256(std::span<const uint8_t> bytes) {
        std::array<char, 65> result{};
        if (!m_sha) return result;
        std::array<uint8_t, 32> raw{};
        if (bytes.size() > (std::numeric_limits<ULONG>::max)() ||
            BCryptHash(m_sha, nullptr, 0, const_cast<uint8_t*>(bytes.data()), static_cast<ULONG>(bytes.size()),
                       raw.data(), static_cast<ULONG>(raw.size())) != 0) {
            m_hashFailed = true;
            return result;
        }
        constexpr char hex[] = "0123456789abcdef";
        for (size_t i = 0; i < raw.size(); ++i) {
            result[2 * i] = hex[raw[i] >> 4];
            result[2 * i + 1] = hex[raw[i] & 15];
        }
        return result;
    }

    std::FILE* m_file = nullptr;
    BCRYPT_ALG_HANDLE m_sha = nullptr;
    uint64_t m_datagrams = 0;
    uint64_t m_vadWindows = 0;
    bool m_hashFailed = false;
    bool m_audioProvenance = false;
    bool m_replaySpans = false;
    bool m_replayResourceOpened = false;
    std::mutex m_mutex;
};

}  // namespace stt
