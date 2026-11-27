#include "network.h"
#include "wire_codec.h"
#include <android/log.h>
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
    m_responseCv.notify_all();
    // Accept owns the client-thread handle until it exits. Interrupt both sockets
    // without closing/reusing their descriptors while a reader can still use them.
    if (m_impl->serverSocket >= 0) shutdown(m_impl->serverSocket, SHUT_RDWR);
    {
        std::lock_guard lock(m_clientMutex);
        if (m_clientSocket >= 0) shutdown(m_clientSocket, SHUT_RDWR);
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
            if (m_clientSocket >= 0) {
                shutdown(m_clientSocket, SHUT_RDWR);
            }
        }

        if (m_clientThread.joinable()) {
            {
                std::lock_guard lock(m_responseMutex);
                m_waitingFinalResponse = false;
            }
            m_responseCv.notify_all();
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
        }

        {
            std::lock_guard lock(m_responseMutex);
            m_waitingFinalResponse = false;
            m_pendingFinalSegmentId = 0;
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
            bool shouldWaitForResponse = false;
            uint32_t pendingSegmentId = 0;
            {
                std::lock_guard<std::mutex> lock(m_responseMutex);
                shouldWaitForResponse = m_waitingFinalResponse;
                pendingSegmentId = m_pendingFinalSegmentId;
            }
            if (shouldWaitForResponse) {
                LOGI("Client write side closed; waiting for final response, segment=%u", pendingSegmentId);
                std::unique_lock<std::mutex> waitLock(m_responseMutex);
                m_responseCv.wait_for(waitLock, std::chrono::seconds(15), [&]() {
                    return !m_waitingFinalResponse || !m_running;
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
        AudioData audio{std::move(message->samples), message->sample_rate, message->channels,
                        message->segment_id, message->isFinal(), message->isCancel()};
        if (audio.is_final) markPendingFinalSegment(audio.segment_id);
        AudioCallback callback;
        { std::lock_guard lock(m_callbackMutex); callback = m_audioCallback; }
        if (callback) callback(std::move(audio));
    }

    closeClientIfCurrent(clientSocket);
}

bool NetworkServer::sendText(const std::string& text, const std::string& emotion, const std::string& event, uint32_t segmentId) {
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
        if (m_clientSocket < 0) return false;
        generation = m_connectionGeneration;
        socket.fd = fcntl(m_clientSocket, F_DUPFD_CLOEXEC, 0);
    }
    if (socket.fd < 0) return false;
    std::span<const uint8_t> remaining{*packet};
    while (!remaining.empty()) {
        const auto n = send(socket.fd, remaining.data(), remaining.size(), MSG_NOSIGNAL);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { shutdown(socket.fd, SHUT_RDWR); return false; }
        remaining = remaining.subspan(static_cast<size_t>(n));
    }
    std::lock_guard lock(m_clientMutex);
    if (generation == m_connectionGeneration) notifySegmentSent(segmentId);
    return true;
}

void NetworkServer::closeClientIfCurrent(int clientSocket) {
    if (clientSocket < 0) return;

    std::lock_guard<std::mutex> lock(m_clientMutex);
    if (m_clientSocket == clientSocket) {
        shutdown(m_clientSocket, SHUT_RDWR);
        close(m_clientSocket);
        m_clientSocket = -1;
    }
}

void NetworkServer::markPendingFinalSegment(uint32_t segmentId) {
    std::lock_guard<std::mutex> lock(m_responseMutex);
    m_pendingFinalSegmentId = segmentId;
    m_waitingFinalResponse = true;
}

void NetworkServer::notifySegmentSent(uint32_t segmentId) {
    std::lock_guard<std::mutex> lock(m_responseMutex);
    if (m_waitingFinalResponse && segmentId == m_pendingFinalSegmentId) {
        m_waitingFinalResponse = false;
        m_pendingFinalSegmentId = 0;
        m_responseCv.notify_all();
    }
}

}
