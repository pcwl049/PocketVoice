#include "network.h"
#include "wire_codec.h"
#include <android/log.h>
#include <algorithm>
#include <cerrno>
#include <fcntl.h>
#include <chrono>
#include <poll.h>
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <mutex>

#define LOG_TAG "STT_Network"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)

namespace stt {
namespace {
struct PinnedFd {
    int fd = -1;
    ~PinnedFd() { if (fd >= 0) close(fd); }
};

bool sendAll(int fd, std::span<const uint8_t> remaining) {
    while (!remaining.empty()) {
        const auto n = send(fd, remaining.data(), remaining.size(), MSG_NOSIGNAL);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        remaining = remaining.subspan(static_cast<size_t>(n));
    }
    return true;
}
} // namespace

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

void NetworkServer::setAudioCapacity(uint32_t mono16kSamples, uint32_t preferredSamples) {
    m_audioCapacity = std::min(mono16kSamples, wire::maxFinalSamples);
    m_preferredAudioCapacity = preferredSamples >= 2 * minimumRecognitionSamples ? preferredSamples : 0;
}

bool NetworkServer::setProfileOffer(const wire::ProfileOffer& profile) {
    if (m_running) return false;
    auto packet = wire::encodeProfileOffer(profile);
    if (!packet) return false;
    m_profilePacket = std::move(*packet);
    return true;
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
            m_capacityNegotiated = false;
            m_terminalDetails = false;
        }

        m_clientThread = std::thread(&NetworkServer::clientThread, this, clientSocket);
    }
}

void NetworkServer::setStagedAudioEnabled(bool enabled) {
    m_stagedAudioEnabled = enabled;
}

void NetworkServer::clientThread(int clientSocket) {
    bool stagingNegotiated = false;
    std::optional<AudioMessage> staged;
    using Clock = std::chrono::steady_clock;
    Clock::time_point stageExpires;
    uint8_t headerBuf[wire::headerSize];
    const auto readAll = [&](std::span<uint8_t> out, Clock::time_point uploadDeadline = Clock::time_point::max()) {
        while (!out.empty()) {
            const auto now = Clock::now();
            if (now >= uploadDeadline) return false;
            if (staged && now >= stageExpires) {
                LOGI("Staged audio expired segment=%u", staged->segment_id);
                staged.reset();
            }
            const auto deadline = staged ? stageExpires : uploadDeadline;
            if (deadline != Clock::time_point::max()) {
                const auto left = std::chrono::ceil<std::chrono::milliseconds>(deadline - now);
                pollfd reader{clientSocket, POLLIN, 0};
                const int ready = poll(&reader, 1, static_cast<int>(left.count()));
                if (ready == 0 || (ready < 0 && errno == EINTR)) continue;
                if (ready < 0) return false;
            }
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
        
        auto header = wire::decodeHeader(wire::asBytes(headerBuf));
        if (!header || header->type == static_cast<uint8_t>(MessageType::Text)) break;
        const bool stagingFrame = header->type == static_cast<uint8_t>(MessageType::StagedAudio);
        if (stagingFrame && (!stagingNegotiated || staged ||
            header->flags != (FLAG_FINAL | FLAG_HAS_SEGMENT_ID) ||
            header->length <= 10 || header->length > 10 + sizeof(float) * m_audioCapacity.load())) break;
        std::vector<uint8_t> payload(header->length);
        if (!readAll(payload, stagingFrame ? Clock::now() + std::chrono::seconds(4) : Clock::time_point::max())) break;
        std::optional<AudioMessage> message;
        if (header->type == static_cast<uint8_t>(MessageType::Config)) {
            const auto control = wire::decodeControl(*header, wire::asBytes(payload));
            if (control && (control->kind == wire::ControlKind::CapacityRequest ||
                            control->kind == wire::ControlKind::ProfileRequest ||
                            control->kind == wire::ControlKind::PreferredCapacityRequest) &&
                !replyToConfiguration(clientSocket, control->kind)) break;
            if (control && control->kind == wire::ControlKind::TerminalDetailsRequest) {
                std::lock_guard lock(m_clientMutex);
                if (m_clientSocket != clientSocket || m_clientRetiring) break;
                if (m_capacityNegotiated) m_terminalDetails = true;
            }
            if (!control) continue;
            if (control->kind == wire::ControlKind::StageRequest && m_stagedAudioEnabled && m_audioCapacity) {
                {
                    std::lock_guard lock(m_clientMutex);
                    stagingNegotiated = m_capacityNegotiated && m_terminalDetails;
                }
                if (stagingNegotiated && !replyToConfiguration(clientSocket, control->kind)) break;
            }
            if (control->kind != wire::ControlKind::StageCommit && control->kind != wire::ControlKind::StageDiscard)
                continue;
            if (!stagingNegotiated) break;
            const bool matches = staged && staged->segment_id == control->value;
            if (control->kind == wire::ControlKind::StageCommit) {
                if (!matches || Clock::now() >= stageExpires) {
                    if (matches) staged.reset();
                    if (!sendConfigPacket(clientSocket, wire::encodeAudioRejection(
                        {control->value, wire::AudioFailure::StageUnavailable}))) break;
                    continue;
                }
                bool active;
                {
                    std::lock_guard lock(m_clientMutex);
                    active = !m_pendingRequests.empty();
                }
                if (active) {
                    staged.reset();
                    if (!sendConfigPacket(clientSocket, wire::encodeAudioRejection(
                        {control->value, wire::AudioFailure::Busy}))) break;
                    continue;
                }
                message = std::move(staged);
            } else if (!matches) {
                continue;
            }
            staged.reset();
            if (!message) continue;
        } else if (stagingFrame) {
            header->type = static_cast<uint8_t>(MessageType::Audio);
            auto decoded = wire::decodeAudio(*header, wire::asBytes(payload));
            if (!decoded || decoded->sample_rate != 16000 || decoded->channels != 1) break;
            LOGI("Staged audio segment=%u samples=%zu", decoded->segment_id, decoded->samples.size());
            staged = std::move(*decoded);
            stageExpires = Clock::now() + std::chrono::seconds(4);
            continue;
        } else if (header->type == static_cast<uint8_t>(MessageType::Audio)) {
            if (staged) break;
            auto decoded = wire::decodeAudio(*header, wire::asBytes(payload));
            if (!decoded) break;
            message = std::move(*decoded);
        } else {
            continue;
        }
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
            const bool reportNoText = m_capacityNegotiated && audio.is_final && segmentKey.has_value();
            m_pendingRequests.push_back({segmentKey, audio.request_active,
                                         reportNoText, reportNoText && m_terminalDetails});
            if (audio.is_final) markPendingFinalSegment(audio);
        }
        AudioCallback callback;
        { std::lock_guard lock(m_callbackMutex); callback = m_audioCallback; }
        if (callback) callback(std::move(audio));
        else finishAudio(audio);
    }

    closeClientIfCurrent(clientSocket);
}

bool NetworkServer::replyToConfiguration(int clientSocket, wire::ControlKind request) {
    const bool capacity = request == wire::ControlKind::CapacityRequest;
    const auto hardLimit = m_audioCapacity.load();
    wire::Packet packet;
    if (capacity) {
        packet = wire::encodeControl(wire::ControlKind::CapacityReply, hardLimit);
    } else if (request == wire::ControlKind::PreferredCapacityRequest) {
        const auto preferred = m_preferredAudioCapacity.load();
        packet = wire::encodeControl(wire::ControlKind::PreferredCapacityReply, preferred < hardLimit ? preferred : 0);
    } else if (request == wire::ControlKind::StageRequest) {
        packet = wire::encodeControl(wire::ControlKind::StageReply, 1);
    } else {
        packet = m_profilePacket;
    }
    return sendConfigPacket(clientSocket, packet, capacity);
}

bool NetworkServer::sendConfigPacket(int clientSocket, const std::vector<uint8_t>& packet, bool capacity) {
    if (packet.empty()) return true;
    std::lock_guard sendLock(m_sendMutex);
    PinnedFd socket;
    uint64_t generation;
    {
        std::lock_guard lock(m_clientMutex);
        if (!m_running || m_clientRetiring || m_clientSocket != clientSocket) return false;
        if (!capacity && !m_capacityNegotiated) return true;
        generation = m_connectionGeneration;
        socket.fd = fcntl(m_clientSocket, F_DUPFD_CLOEXEC, 0);
        if (socket.fd < 0) {
            retireClient();
            return false;
        }
    }
    const bool sent = sendAll(socket.fd, packet);
    std::lock_guard lock(m_clientMutex);
    if (generation != m_connectionGeneration || m_clientRetiring) return false;
    if (!sent) retireClient();
    else if (capacity) m_capacityNegotiated = true;
    return sent;
}

bool NetworkServer::sendText(const std::string& text, const std::string& emotion, const std::string& event,
                             const AudioData& request) {
    if (text.empty()) return finishAudio(request);
    const auto segmentId = request.segment_id;
    auto eventCode = AudioEvent::Unknown;
    if (event == "Speech" || event == "<|Speech|>") eventCode = AudioEvent::Speech;
    else if (event == "Music" || event == "<|Music|>") eventCode = AudioEvent::Music;
    else if (event == "Noise" || event == "<|Noise|>") eventCode = AudioEvent::Noise;
    const uint8_t flags = FLAG_HAS_SEGMENT_ID | (emotion.empty() ? 0 : 1) | (event.empty() ? 0 : 2);
    auto packet = wire::encodeText(text, parseEmotion(emotion), eventCode, flags, segmentId);
    if (!packet) return false;
    return publishResponse(request, std::move(*packet));
}

bool NetworkServer::acceptAudio(const AudioData& request) {
    return publishResponse(request, {}, std::nullopt, true);
}

bool NetworkServer::finishAudio(const AudioData& request) {
    return publishResponse(request, {});
}

bool NetworkServer::rejectAudio(const AudioData& request, wire::AudioFailure reason) {
    return publishResponse(request, {}, reason);
}

bool NetworkServer::publishResponse(const AudioData& request, wire::Packet packet,
                                    std::optional<wire::AudioFailure> failure, bool accepting) {
    // Serialize entire frames. Pin the socket so reconnect/stop can shut down
    // a blocked writer without waiting for ownership of the send mutex.
    std::lock_guard sendLock(m_sendMutex);
    PinnedFd socket;
    uint64_t generation;
    {
        std::lock_guard lock(m_clientMutex);
        if (!m_running || m_clientRetiring || m_clientSocket < 0 ||
            request.connection_generation != m_connectionGeneration ||
            !request.request_active || !request.request_active->load()) return false;
        const auto pending = std::find_if(m_pendingRequests.begin(), m_pendingRequests.end(),
            [&](const PendingRequest& item) { return item.active == request.request_active; });
        if (pending == m_pendingRequests.end()) return false;
        if (accepting) {
            if (!pending->reportFailure || pending->accepted) return false;
            packet = wire::encodeControl(wire::ControlKind::Accepted, *pending->segmentId);
        } else if (failure && pending->reportFailure) {
            packet = wire::encodeAudioRejection({*pending->segmentId, *failure});
        } else if (packet.empty() && pending->reportNoText) {
            packet = wire::encodeControl(wire::ControlKind::NoText, *pending->segmentId);
        }
        if (!packet.empty()) {
            socket.fd = fcntl(m_clientSocket, F_DUPFD_CLOEXEC, 0);
            if (socket.fd < 0) {
                retireClient();
                return false;
            }
        }
        // Claim publication under the same lock as CANCEL and replacement.
        if (accepting) {
            pending->accepted = true;
        } else {
            request.request_active->store(false);
            m_pendingRequests.erase(pending);
        }
        generation = m_connectionGeneration;
    }
    const bool sent = sendAll(socket.fd, packet);
    std::lock_guard lock(m_clientMutex);
    if (generation == m_connectionGeneration) {
        if (!sent) retireClient();
        else if (!accepting) notifyRequestFinished(request.request_active);
    }
    return sent;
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
