#pragma once

#include "../../common/wire_codec.h"
#include <string>
#include <functional>
#include <thread>
#include <atomic>
#include <cstdint>
#include <memory>
#include <mutex>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <optional>
#include <vector>

namespace stt {

struct TextResult {
    std::string text;
    std::string emotion;
    std::string event;
    uint32_t segment_id = 0;
    bool success = false;
};

class NetworkClient {
public:
    using TextCallback = std::function<void(const TextResult&)>;
    using ErrorCallback = std::function<void(const std::string&)>;
    using AudioFlowObserver = std::function<void(const char*, uint64_t, uint32_t, size_t)>;
    
    NetworkClient();
    ~NetworkClient();
    
    bool connect(const std::string& host, int port, bool negotiateCapacity = true,
                 bool usePreferredAudioCapacity = false, bool stageAudio = false);
    void disconnect();
    bool isConnected() const;
    
    void sendAudio(const float* samples, size_t numSamples, bool isFinal = false, uint32_t segmentId = 0);
    std::optional<uint32_t> audioCapacity();
    std::optional<uint32_t> preferredAudioCapacity();
    std::optional<wire::ProfileOffer> profileOffer();
    bool sendFinalAudio(std::vector<std::vector<float>> chunks, uint32_t firstId);
    bool waitForQueuedAudio(std::chrono::seconds timeout, bool allowPeerEofAfterDrain = false);
    const char* checkAudioProblem();
    void setTextCallback(TextCallback callback);
    void setErrorCallback(ErrorCallback callback);
    void setAudioFlowObserver(AudioFlowObserver observer);
    
private:
    void receiveThread();
    bool sendBytes(const uint8_t* data, size_t len);
    bool sendNextAudioLocked();
    void finishQueuedAudio(uint32_t segmentId, const char* outcome, const char* failure = nullptr);
    void discardExpiredAudioLocked(std::chrono::steady_clock::time_point now);
    bool expireInFlightAudioLocked(std::chrono::steady_clock::time_point now);
    void traceAudioFlow(const char* event, uint32_t id, size_t samples,
                        std::chrono::steady_clock::time_point now, std::chrono::steady_clock::time_point queued);
    void auditAudioFlow(const char* event, uint32_t id, size_t samples);

    struct PendingAudio {
        uint32_t id;
        std::vector<float> samples;
        std::chrono::steady_clock::time_point expires;
    };
    
    struct Impl;
    std::unique_ptr<Impl> m_impl;
    std::mutex m_callbackMutex;
    std::mutex m_sendMutex;
    std::mutex m_audioMutex;
    AudioFlowObserver m_audioFlowObserver;
    uint64_t m_connectionEpoch = 0;
    std::condition_variable m_audioCv;
    bool m_awaitingCapacity = false;
    bool m_awaitingProfile = false;
    bool m_awaitingPreferredCapacity = false;
    bool m_awaitingStage = false;
    bool m_stageNegotiated = false;
    std::chrono::steady_clock::time_point m_configurationDeadline;
    bool m_requestedTerminalDetails = false;
    std::optional<wire::ProfileOffer> m_profileOffer;
    std::optional<uint32_t> m_audioCapacity;
    std::optional<uint32_t> m_preferredAudioCapacity;
    std::deque<PendingAudio> m_pendingAudio;
    size_t m_pendingSamples = 0;
    bool m_expiredAudio = false;
    bool m_audioDropped = false;
    const char* m_audioFailure = nullptr;
    std::optional<uint32_t> m_inFlightAudio;
    std::optional<uint32_t> m_stagedAudio;
    bool m_inFlightAccepted = false;
    std::chrono::steady_clock::time_point m_audioDeadline;
    
    std::atomic<bool> m_running{false};
    std::atomic<bool> m_connected{false};
    std::thread m_receiveThread;
    
    TextCallback m_textCallback;
    ErrorCallback m_errorCallback;
    
    std::string m_host;
    int m_port = 18080;
};

}
