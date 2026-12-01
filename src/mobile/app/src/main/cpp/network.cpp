#include "network.h"
#include "wire_codec.h"
#include <android/log.h>
#include <algorithm>
#include <cerrno>
#include <fcntl.h>
#include <chrono>
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <mutex>

#define LOG_TAG "STT_Network"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)

namespace stt {

struct NetworkServer::Impl {
    int serverSocket = -1;
};

NetworkServer::NetworkServer() : m_impl(std::make_unique<Impl>()) {}

NetworkServer::~NetworkServer() {
    stop();
}

bool NetworkServer::start(int port) {
    m_port = port;
    
    m_impl->serverSocket = socket(AF_INET, SOCK_STREAM, 0);
    if (m_impl->serverSocket < 0) {
        LOGE("Failed to create socket");
        return false;
    }
    
    int opt = 1;
    setsockopt(m_impl->serverSocket, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    
    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;
    addr.sin_port = htons(port);
    
    if (bind(m_impl->serverSocket, (sockaddr*)&addr, sizeof(addr)) < 0) {
        LOGE("Failed to bind port %d", port);
        close(m_impl->serverSocket);
        m_impl->serverSocket = -1;
        return false;
    }
    
    if (listen(m_impl->serverSocket, 1) < 0) {
        LOGE("Failed to listen");
        close(m_impl->serverSocket);
        m_impl->serverSocket = -1;
        return false;
    }
    
    m_running = true;
    m_acceptThread = std::thread(&NetworkServer::acceptThread, this);
    
    LOGI("Server started on port %d", port);
    return true;
}

void NetworkServer::stop() {
    m_running = false;
    // Accept owns the client-thread handle until it exits. Interrupt both sockets
    // without closing/reusing their descriptors while a reader can still use them.
    if (m_impl->serverSocket >= 0) shutdown(m_impl->serverSocket, SHUT_RDWR);
    {
        std::lock_guard lock(m_clientMutex);
        retireClient();
    }
    if (m_acceptThread.joinable()) m_acceptThread.join();
    if (m_impl->serverSocket >= 0) {
        close(m_impl->serverSocket);
        m_impl->serverSocket = -1;
    }
    if (m_clientThread.joinable()) m_clientThread.join();
    LOGI("Server stopped");
}

bool NetworkServer::isRunning() const {
    return m_running;
}

void NetworkServer::setAudioCallback(AudioCallback callback) {
    std::lock_guard lock(m_callbackMutex);
    m_audioCallback = std::move(callback);
}

void NetworkServer::setErrorCallback(ErrorCallback callback) {
    std::lock_guard lock(m_callbackMutex);
    m_errorCallback = std::move(callback);
}

void NetworkServer::acceptThread() {
    while (m_running) {
        LOGI("Waiting for connection");
        
        sockaddr_in clientAddr = {};
        socklen_t clientLen = sizeof(clientAddr);
        
        int clientSocket = accept(m_impl->serverSocket, (sockaddr*)&clientAddr, &clientLen);
        
        if (clientSocket < 0) {
            if (m_running) {
                LOGE("Accept failed");
            }
            continue;
        }
        
        char clientIp[INET_ADDRSTRLEN];
        inet_ntop(AF_INET, &clientAddr.sin_addr, clientIp, INET_ADDRSTRLEN);
        LOGI("Client connected: %s:%d", clientIp, ntohs(clientAddr.sin_port));
        
        {
            std::lock_guard<std::mutex> lock(m_clientMutex);
            retireClient();
        }

        if (m_clientThread.joinable()) {
            m_clientThread.join();
        }

        {
            std::lock_guard<std::mutex> lock(m_clientMutex);
            if (!m_running) {
                close(clientSocket);
                break;
            }
            ++m_connectionGeneration;
            m_clientSocket = clientSocket;
            m_clientRetiring = false;
        }

        m_clientThread = std::thread(&NetworkServer::clientThread, this, clientSocket);
    }
}

void NetworkServer::clientThread(int clientSocket) {
    uint8_t headerBuf[wire::headerSize];
    const auto readAll = [&](std::span<uint8_t> out) {
        while (!out.empty()) {
            const auto n = recv(clientSocket, out.data(), out.size(), 0);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) return false;
            out = out.subspan(static_cast<size_t>(n));
        }
        return true;
    };
    
    while (m_running && clientSocket >= 0) {
        if (!readAll(headerBuf)) {
            std::unique_lock waitLock(m_responseMutex);
            if (!m_pendingFinalRequests.empty()) {
                LOGI("Client write side closed; waiting for %zu final responses", m_pendingFinalRequests.size());
                m_responseCv.wait_for(waitLock, std::chrono::seconds(15), [&]() {
                    return m_pendingFinalRequests.empty() || !m_running;
                });
            } else {
                LOGI("Client disconnected");
            }
            break;
        }
        
        const auto header = wire::decodeHeader(wire::asBytes(headerBuf));
        if (!header || header->type == static_cast<uint8_t>(MessageType::Text)) break;
        std::vector<uint8_t> payload(header->length);
        if (!readAll(payload)) break;
        if (header->type != static_cast<uint8_t>(MessageType::Audio)) continue;
        auto message = wire::decodeAudio(*header, wire::asBytes(payload));
        if (!message) break;
        const auto segmentKey = message->hasSegmentId()
            ? std::optional{message->segment_id} : std::nullopt;
        AudioData audio{std::move(message->samples), message->sample_rate, message->channels,
                        message->segment_id, message->isFinal(), message->isCancel()};
        {
            std::lock_guard lock(m_clientMutex);
            if (!m_running || m_clientRetiring || m_clientSocket != clientSocket) break;
            if (audio.is_cancel) {
                std::erase_if(m_pendingRequests, [&](const PendingRequest& request) {
                    if (request.segmentId != segmentKey) return false;
                    request.active->store(false);
                    notifyRequestFinished(request.active);
                    return true;
                });
                continue;
            }
            audio.connection_generation = m_connectionGeneration;
            audio.request_active = std::make_shared<std::atomic<bool>>(true);
            m_pendingRequests.push_back({segmentKey, audio.request_active});
            if (audio.is_final) markPendingFinalSegment(audio);
        }
        AudioCallback callback;
        { std::lock_guard lock(m_callbackMutex); callback = m_audioCallback; }
        if (callback) callback(std::move(audio));
        else finishAudio(audio);
    }

    closeClientIfCurrent(clientSocket);
}

bool NetworkServer::sendText(const std::string& text, const std::string& emotion, const std::string& event,
                             const AudioData& request) {
    const auto segmentId = request.segment_id;
    auto eventCode = AudioEvent::Unknown;
    if (event == "Speech" || event == "<|Speech|>") eventCode = AudioEvent::Speech;
    else if (event == "Music" || event == "<|Music|>") eventCode = AudioEvent::Music;
    else if (event == "Noise" || event == "<|Noise|>") eventCode = AudioEvent::Noise;
    const uint8_t flags = FLAG_HAS_SEGMENT_ID | (emotion.empty() ? 0 : 1) | (event.empty() ? 0 : 2);
    auto packet = wire::encodeText(text, parseEmotion(emotion), eventCode, flags, segmentId);
    if (!packet) return false;
    // Do not hold the ownership mutex inside send(): shutdown on stop/reconnect
    // must be able to wake a blocked writer. Pin the socket with a private fd.
    std::lock_guard sendLock(m_sendMutex);
    struct PinnedFd {
        int fd = -1;
        ~PinnedFd() { if (fd >= 0) close(fd); }
    } socket;
    uint64_t generation;
    {
        std::lock_guard lock(m_clientMutex);
        if (!m_running || m_clientRetiring || m_clientSocket < 0 || request.connection_generation != m_connectionGeneration ||
            !request.request_active || !request.request_active->load()) return false;
        if (!text.empty()) {
            socket.fd = fcntl(m_clientSocket, F_DUPFD_CLOEXEC, 0);
            if (socket.fd < 0) return false;
        }
        // Claim publication under the same lock as CANCEL and connection replacement.
        request.request_active->store(false);
        std::erase_if(m_pendingRequests, [&](const PendingRequest& pending) {
            return pending.active == request.request_active;
        });
        generation = m_connectionGeneration;
    }
    std::span<const uint8_t> remaining{*packet};
    if (text.empty()) remaining = {};
    bool sent = true;
    while (!remaining.empty()) {
        const auto n = send(socket.fd, remaining.data(), remaining.size(), MSG_NOSIGNAL);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            sent = false;
            break;
        }
        remaining = remaining.subspan(static_cast<size_t>(n));
    }
    std::lock_guard lock(m_clientMutex);
    if (generation == m_connectionGeneration) {
        if (sent) notifyRequestFinished(request.request_active);
        else retireClient();
    }
    return sent;
}

void NetworkServer::finishAudio(const AudioData& request) {
    std::lock_guard lock(m_clientMutex);
    if (request.connection_generation != m_connectionGeneration || !request.request_active ||
        !request.request_active->exchange(false)) return;
    std::erase_if(m_pendingRequests, [&](const PendingRequest& pending) {
        return pending.active == request.request_active;
    });
    notifyRequestFinished(request.request_active);
}

void NetworkServer::retireClient() {
    m_clientRetiring = true;
    for (const auto& request : m_pendingRequests) request.active->store(false);
    m_pendingRequests.clear();
    {
        std::lock_guard lock(m_responseMutex);
        m_pendingFinalRequests.clear();
    }
    m_responseCv.notify_all();
    if (m_clientSocket >= 0) shutdown(m_clientSocket, SHUT_RDWR);
}

void NetworkServer::closeClientIfCurrent(int clientSocket) {
    if (clientSocket < 0) return;

    std::lock_guard<std::mutex> lock(m_clientMutex);
    if (m_clientSocket == clientSocket) {
        retireClient();
        close(m_clientSocket);
        m_clientSocket = -1;
    }
}

void NetworkServer::markPendingFinalSegment(const AudioData& request) {
    std::lock_guard<std::mutex> lock(m_responseMutex);
    m_pendingFinalRequests.push_back(request.request_active);
}

void NetworkServer::notifyRequestFinished(const std::shared_ptr<std::atomic<bool>>& active) {
    std::lock_guard<std::mutex> lock(m_responseMutex);
    if (std::erase(m_pendingFinalRequests, active) && m_pendingFinalRequests.empty()) {
        m_responseCv.notify_all();
    }
}

}
