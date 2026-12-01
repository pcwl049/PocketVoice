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

struct AudioData {
    std::vector<float> samples;
    uint32_t sample_rate = 16000;
    uint16_t channels = 1;
    uint32_t segment_id = 0;
    bool is_final = false;
    bool is_cancel = false;
    uint64_t connection_generation = 0;
    std::shared_ptr<std::atomic<bool>> request_active;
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
    
    bool sendText(const std::string& text, const std::string& emotion, const std::string& event, const AudioData& request);
    void finishAudio(const AudioData& request);
    
private:
    void acceptThread();
    void clientThread(int clientSocket);
    void closeClientIfCurrent(int clientSocket);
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
    uint64_t m_connectionGeneration = 0;
    struct PendingRequest {
        std::optional<uint32_t> segmentId;
        std::shared_ptr<std::atomic<bool>> active;
    };
    std::vector<PendingRequest> m_pendingRequests;
    std::mutex m_responseMutex;
    std::condition_variable m_responseCv;
    std::vector<std::shared_ptr<std::atomic<bool>>> m_pendingFinalRequests;
};

}
