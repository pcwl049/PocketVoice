#pragma once

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <functional>
#include <thread>
#include <atomic>
#include <vector>
#include <mutex>
#include <condition_variable>

namespace stt {

namespace wire { struct ProfileOffer; enum class AudioFailure : uint32_t; enum class ControlKind : uint8_t; }

struct AudioData {
    std::vector<float> samples;
    uint32_t sample_rate = 16000;
    uint16_t channels = 1;
    uint32_t segment_id = 0;
    bool is_final = false;
    bool is_cancel = false;
    uint64_t connection_generation = 0;
    std::shared_ptr<std::atomic<bool>> request_active;
    uint64_t history_token = 0;
};

class NetworkServer {
public:
    using AudioCallback = std::function<void(AudioData)>;
    using ErrorCallback = std::function<void(const std::string&)>;
    
    NetworkServer();
    ~NetworkServer();
    
    bool start(int port);
    void stop();
    bool isRunning() const;
    
    void setAudioCallback(AudioCallback callback);
    void setErrorCallback(ErrorCallback callback);
    void setAudioCapacity(uint32_t mono16kSamples, uint32_t preferredSamples = 0);
    void setStagedAudioEnabled(bool enabled);
    bool setProfileOffer(const wire::ProfileOffer& profile);
    
    bool sendText(const std::string& text, const std::string& emotion, const std::string& event, const AudioData& request);
    bool acceptAudio(const AudioData& request);
    bool finishAudio(const AudioData& request);
    bool rejectAudio(const AudioData& request, wire::AudioFailure reason);
    
private:
    void acceptThread();
    void clientThread(int clientSocket);
    void closeClientIfCurrent(int clientSocket);
    bool replyToConfiguration(int clientSocket, wire::ControlKind request);
    bool sendConfigPacket(int clientSocket, const std::vector<uint8_t>& packet, bool capacity = false);
    bool publishResponse(const AudioData& request, std::vector<uint8_t> packet,
                         std::optional<wire::AudioFailure> failure = std::nullopt, bool accepting = false);
    void retireClient();  // Called with m_clientMutex held.
    void markPendingFinalSegment(const AudioData& request);
    void notifyRequestFinished(const std::shared_ptr<std::atomic<bool>>& active);
    
    struct Impl;
    std::unique_ptr<Impl> m_impl;
    std::mutex m_callbackMutex;
    
    std::atomic<bool> m_running{false};
    std::thread m_acceptThread;
    std::thread m_clientThread;
    std::mutex m_clientMutex;
    std::mutex m_sendMutex;
    
    AudioCallback m_audioCallback;
    ErrorCallback m_errorCallback;
    
    int m_port = 18080;
    int m_clientSocket = -1;
    bool m_clientRetiring = false;
    bool m_capacityNegotiated = false;
    bool m_terminalDetails = false;
    std::atomic<uint32_t> m_audioCapacity{0};
    std::atomic<uint32_t> m_preferredAudioCapacity{0};
    std::atomic<bool> m_stagedAudioEnabled{false};
    std::vector<uint8_t> m_profilePacket;
    uint64_t m_connectionGeneration = 0;
    struct PendingRequest {
        std::optional<uint32_t> segmentId;
        std::shared_ptr<std::atomic<bool>> active;
        bool reportNoText;
        bool reportFailure;
        bool accepted = false;
    };
    std::vector<PendingRequest> m_pendingRequests;
    std::mutex m_responseMutex;
    std::condition_variable m_responseCv;
    std::vector<std::shared_ptr<std::atomic<bool>>> m_pendingFinalRequests;
};

}
