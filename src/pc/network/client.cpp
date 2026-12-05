#include "client.h"
#include "../pc_logger.h"
#include "../../common/wire_codec.h"
#include <algorithm>
#include <utility>

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <winsock2.h>
#include <ws2tcpip.h>

#pragma comment(lib, "ws2_32.lib")

namespace stt {

namespace {
using SteadyClock = std::chrono::steady_clock;
constexpr auto kAudioQueueLifetime = std::chrono::seconds(4);
constexpr long kTcpConnectTimeoutSeconds = 3;

int connectTcp(SOCKET socket, const sockaddr_in& address) {
    u_long nonblocking = 1;
    if (ioctlsocket(socket, FIONBIO, &nonblocking) == SOCKET_ERROR) return WSAGetLastError();
    if (::connect(socket, reinterpret_cast<const sockaddr*>(&address), sizeof(address)) == SOCKET_ERROR) {
        const int error = WSAGetLastError();
        if (error != WSAEWOULDBLOCK) return error;

        fd_set writable, failed;
        FD_ZERO(&writable);
        FD_ZERO(&failed);
        FD_SET(socket, &writable);
        FD_SET(socket, &failed);
        timeval timeout{kTcpConnectTimeoutSeconds, 0};
        const int ready = select(0, nullptr, &writable, &failed, &timeout);
        if (ready == SOCKET_ERROR) return WSAGetLastError();
        if (ready == 0) return WSAETIMEDOUT;

        int connectError = 0;
        int length = sizeof(connectError);
        if (getsockopt(socket, SOL_SOCKET, SO_ERROR, reinterpret_cast<char*>(&connectError), &length) == SOCKET_ERROR) {
            return WSAGetLastError();
        }
        if (connectError != 0) return connectError;
        if (!FD_ISSET(socket, &writable)) return WSAECONNABORTED;
    }
    nonblocking = 0;
    if (ioctlsocket(socket, FIONBIO, &nonblocking) == SOCKET_ERROR) return WSAGetLastError();
    return 0;
}

struct FailureNotice {
    const char* outcome;
    const char* message;
};

FailureNotice audioFailureNotice(wire::AudioFailure reason) {
    switch (reason) {
    case wire::AudioFailure::Busy: return {"device_busy", "Phone audio queue is full"};
    case wire::AudioFailure::InvalidAudio: return {"device_invalid_audio", "Phone rejected the audio format or length"};
    case wire::AudioFailure::Capacity: return {"device_capacity", "Phone could not recognize audio above its capacity"};
    case wire::AudioFailure::DecodeFailed: return {"device_decode_failed", "Phone recognition failed"};
    case wire::AudioFailure::Stopped: return {"device_stopped", "Phone recognition service stopped"};
    case wire::AudioFailure::StageUnavailable: return {"device_stage_unavailable", "Phone no longer holds the staged audio"};
    }
    return {"device_decode_failed", "Phone recognition failed"};
}

}

void NetworkClient::auditAudioFlow(const char* event, uint32_t id, size_t samples) {
    if (m_audioFlowObserver) m_audioFlowObserver(event, m_connectionEpoch, id, samples);
}

void NetworkClient::traceAudioFlow(const char* event, uint32_t id, size_t samples,
                                  SteadyClock::time_point time, SteadyClock::time_point queued) {
    auditAudioFlow(event, id, samples);
    const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(time.time_since_epoch()).count();
    const auto age = std::chrono::duration_cast<std::chrono::milliseconds>(time - queued).count();
    pcLogf(PcLogLevel::Info, "AudioFlow", "event=%s segment=%u mono_ms=%lld samples=%zu age_ms=%lld",
           event, id, static_cast<long long>(ms), samples, static_cast<long long>(age));
}

struct NetworkClient::Impl {
    SOCKET socket = INVALID_SOCKET;
    bool winsockReady = false;
};

NetworkClient::NetworkClient() : m_impl(std::make_unique<Impl>()) {}

NetworkClient::~NetworkClient() {
    disconnect();
    if (m_impl->winsockReady) WSACleanup();
}

bool NetworkClient::connect(const std::string& host, int port, bool negotiateCapacity,
                            bool usePreferredAudioCapacity, bool stageAudio) {
    disconnect();
    m_host = host;
    m_port = port;
    
    WSADATA wsaData;
    if (!m_impl->winsockReady && WSAStartup(MAKEWORD(2, 2), &wsaData) != 0) {
        pcLog(PcLogLevel::Error, "Network", "WSAStartup failed");
        return false;
    }
    
    m_impl->winsockReady = true;
    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    if (port <= 0 || port > 65535 || inet_pton(AF_INET, host.c_str(), &addr.sin_addr) != 1) {
        pcLog(PcLogLevel::Error, "Network", "Invalid IPv4 endpoint");
        return false;
    }
    addr.sin_port = htons(static_cast<u_short>(port));

    const SOCKET socketHandle = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (socketHandle == INVALID_SOCKET) {
        pcLog(PcLogLevel::Error, "Network", "Failed to create socket");
        return false;
    }
    const DWORD sendTimeoutMs = 2000;
    if (setsockopt(socketHandle, SOL_SOCKET, SO_SNDTIMEO,
                   reinterpret_cast<const char*>(&sendTimeoutMs), sizeof(sendTimeoutMs)) == SOCKET_ERROR) {
        pcLog(PcLogLevel::Error, "Network", "Failed to configure the socket send timeout");
        closesocket(socketHandle);
        return false;
    }

    pcLogf(PcLogLevel::Info, "Network", "Connecting to %s:%d", host.c_str(), port);

    if (const int error = connectTcp(socketHandle, addr); error != 0) {
        pcLogf(PcLogLevel::Error, "Network", "Connection failed: %d", error);
        closesocket(socketHandle);
        return false;
    }
    m_impl->socket = socketHandle;
    
    {
        std::lock_guard lock(m_audioMutex);
        ++m_connectionEpoch;
        m_awaitingCapacity = negotiateCapacity;
        auditAudioFlow("connection_opened", 0, 0);
    }
    m_connected = true;
    m_running = true;
    m_receiveThread = std::thread(&NetworkClient::receiveThread, this);
    if (negotiateCapacity) {
        const auto probe = wire::encodeControl(wire::ControlKind::CapacityRequest, 0);
        if (!sendBytes(probe.data(), probe.size())) {
            disconnect();
            return false;
        }
        std::unique_lock lock(m_audioMutex);
        m_audioCv.wait_for(lock, std::chrono::milliseconds(250), [&] {
            return !m_awaitingCapacity || !m_connected;
        });
        m_awaitingCapacity = false;
        const bool queryProfile = m_connected && m_audioCapacity.has_value();
        m_awaitingProfile = queryProfile;
        m_requestedTerminalDetails = queryProfile;
        const bool queryPreferred = queryProfile && usePreferredAudioCapacity && m_audioCapacity.value_or(0) > 0;
        const bool queryStage = queryProfile && stageAudio && m_audioCapacity.value_or(0) > 0;
        m_awaitingPreferredCapacity = queryPreferred;
        m_awaitingStage = queryStage;
        if (queryPreferred || queryStage) m_configurationDeadline = SteadyClock::now() + std::chrono::milliseconds(250);
        lock.unlock();
        if (queryProfile) {
            auto request = wire::encodeControl(wire::ControlKind::ProfileRequest, 0);
            const auto details = wire::encodeControl(wire::ControlKind::TerminalDetailsRequest, 0);
            request.insert(request.end(), details.begin(), details.end());
            if (queryPreferred) {
                const auto preferred = wire::encodeControl(wire::ControlKind::PreferredCapacityRequest, 0);
                request.insert(request.end(), preferred.begin(), preferred.end());
            }
            if (queryStage) {
                const auto stage = wire::encodeControl(wire::ControlKind::StageRequest, 0);
                request.insert(request.end(), stage.begin(), stage.end());
            }
            if (!sendBytes(request.data(), request.size())) {
                disconnect();
                return false;
            }
            if (queryPreferred || queryStage) {
                lock.lock();
                m_audioCv.wait_until(lock, m_configurationDeadline, [&] {
                    return (!m_awaitingPreferredCapacity && !m_awaitingStage) || !m_connected;
                });
                m_awaitingPreferredCapacity = false;
                m_awaitingStage = false;
            }
        }
    }
    
    pcLogf(PcLogLevel::Info, "Network", "Connected to %s:%d", host.c_str(), port);
    return m_connected;
}

void NetworkClient::disconnect() {
    if (!m_running && !m_connected && m_impl->socket == INVALID_SOCKET) {
        return;
    }

    m_running = false;
    
    m_connected = false;
    // Keep the handle alive until the receiver exits. shutdown wakes blocking I/O.
    if (m_impl->socket != INVALID_SOCKET) shutdown(m_impl->socket, SD_BOTH);
    
    if (m_receiveThread.joinable()) {
        m_receiveThread.join();
    }
    {
        std::lock_guard lock(m_audioMutex);
        if (m_audioFlowObserver) {
            for (const auto& pending : m_pendingAudio)
                auditAudioFlow("disconnected_pending", pending.id, pending.samples.size());
            if (m_inFlightAudio) auditAudioFlow("disconnected_inflight", *m_inFlightAudio, 0);
            auditAudioFlow("connection_closed", 0, 0);
        }
        m_awaitingCapacity = false;
        m_awaitingProfile = false;
        m_awaitingPreferredCapacity = false;
        m_awaitingStage = false;
        m_stageNegotiated = false;
        m_requestedTerminalDetails = false;
        m_profileOffer.reset();
        m_audioCapacity.reset();
        m_preferredAudioCapacity.reset();
        m_pendingAudio.clear();
        m_pendingSamples = 0;
        m_expiredAudio = false;
        m_audioDropped = false;
        m_audioFailure = nullptr;
        m_inFlightAudio.reset();
        m_stagedAudio.reset();
    }
    m_audioCv.notify_all();
    
    {
        std::lock_guard lock(m_sendMutex);
        if (m_impl->socket != INVALID_SOCKET) closesocket(m_impl->socket);
        m_impl->socket = INVALID_SOCKET;
    }
    pcLog(PcLogLevel::Info, "Network", "Disconnected");
}

bool NetworkClient::isConnected() const {
    return m_connected;
}

void NetworkClient::sendAudio(const float* samples, size_t numSamples, bool isFinal, uint32_t segmentId) {
    if (!m_connected || (numSamples && !samples)) return;
    auto packet = wire::encodeAudio({samples, numSamples}, 16000, 1,
                                    FLAG_HAS_SEGMENT_ID | (isFinal ? FLAG_FINAL : 0), segmentId);
    if (!packet) {
        pcLog(PcLogLevel::Warning, "Network", "Audio exceeds wire frame limit");
        return;
    }
    sendBytes(packet->data(), packet->size());
}

std::optional<uint32_t> NetworkClient::audioCapacity() {
    std::lock_guard lock(m_audioMutex);
    return m_audioCapacity;
}

std::optional<uint32_t> NetworkClient::preferredAudioCapacity() {
    std::lock_guard lock(m_audioMutex);
    return m_preferredAudioCapacity;
}

std::optional<wire::ProfileOffer> NetworkClient::profileOffer() {
    std::lock_guard lock(m_audioMutex);
    return m_profileOffer;
}

bool NetworkClient::sendFinalAudio(std::vector<std::vector<float>> chunks, uint32_t firstId) {
    std::lock_guard lock(m_audioMutex);
    if (!m_connected || chunks.empty()) return false;
    if (!m_audioCapacity) {
        if (chunks.size() != 1) return false;
        auto packet = wire::encodeAudio(chunks.front(), 16000, 1, FLAG_FINAL | FLAG_HAS_SEGMENT_ID, firstId);
        auditAudioFlow("legacy_send_begin", firstId, chunks.front().size());
        const bool sent = packet && sendBytes(packet->data(), packet->size());
        auditAudioFlow(sent ? "legacy_sent" : "write_failed", firstId, chunks.front().size());
        return sent;
    }
    constexpr size_t maxQueuedSamples = 16000 * 60;
    const auto now = std::chrono::steady_clock::now();
    discardExpiredAudioLocked(now);
    size_t queued = m_pendingSamples;
    for (const auto& chunk : chunks) {
        if (chunk.empty() || chunk.size() > maxQueuedSamples - queued ||
            (*m_audioCapacity && chunk.size() > *m_audioCapacity)) {
            m_audioDropped = true;
            for (const auto& rejected : chunks) {
                traceAudioFlow("rejected", firstId++, rejected.size(), now, now);
            }
            return false;
        }
        queued += chunk.size();
    }
    for (auto& chunk : chunks) {
        traceAudioFlow("queued", firstId, chunk.size(), now, now);
        m_pendingAudio.push_back({firstId++, std::move(chunk), now + kAudioQueueLifetime});
    }
    m_pendingSamples = queued;
    const bool sent = sendNextAudioLocked();
    m_audioCv.notify_all();
    return sent;
}

bool NetworkClient::sendNextAudioLocked() {
    while (m_connected) {
        discardExpiredAudioLocked(SteadyClock::now());
        if (!m_connected) return false;
        if (m_pendingAudio.empty()) return true;
        const auto& next = m_pendingAudio.front();
        if (m_inFlightAudio) {
            if (!m_stageNegotiated || !m_inFlightAccepted || m_stagedAudio) return true;
            const auto packet = wire::encodeStagedAudio(next.samples, next.id);
            if (SteadyClock::now() >= next.expires) continue;
            if (!packet || !sendBytes(packet->data(), packet->size())) return false;
            m_stagedAudio = next.id;
            auditAudioFlow("staged", next.id, next.samples.size());
            pcLogf(PcLogLevel::Info, "Timeline", "event=audio_staged segment=%u", next.id);
            return true;
        }
        const bool wasStaged = m_stagedAudio == next.id;
        auto packet = wasStaged ? wire::Result<wire::Packet>(wire::encodeControl(wire::ControlKind::StageCommit, next.id))
                                : wire::encodeAudio(next.samples, 16000, 1, FLAG_FINAL | FLAG_HAS_SEGMENT_ID, next.id);
        const auto time = SteadyClock::now();
        if (time >= next.expires) continue;
        pcLogf(PcLogLevel::Info, "Timeline", "event=audio_send_begin segment=%u mono_ms=%lld", next.id,
               static_cast<long long>(std::chrono::duration_cast<std::chrono::milliseconds>(time.time_since_epoch()).count()));
        auditAudioFlow("send_begin", next.id, next.samples.size());
        if (!packet || !sendBytes(packet->data(), packet->size())) {
            auditAudioFlow("write_failed", next.id, next.samples.size());
            return false;
        }
        if (wasStaged) m_stagedAudio.reset();
        traceAudioFlow("sent", next.id, next.samples.size(), time, next.expires - kAudioQueueLifetime);
        m_inFlightAudio = next.id;
        m_inFlightAccepted = false;
        m_audioDeadline = time + std::chrono::seconds(30);
        m_pendingSamples -= next.samples.size();
        m_pendingAudio.pop_front();
        return true;
    }
    return false;
}

void NetworkClient::finishQueuedAudio(uint32_t segmentId, const char* outcome, const char* failure) {
    {
        std::lock_guard lock(m_audioMutex);
        if (!m_connected || m_inFlightAudio != segmentId || (failure && !m_requestedTerminalDetails)) return;
        const auto now = SteadyClock::now();
        if (expireInFlightAudioLocked(now)) return;
        traceAudioFlow(outcome, segmentId, 0, now, now);
        if (failure) {
            m_audioDropped = true;
            m_audioFailure = failure;
            pcLogf(PcLogLevel::Warning, "Network", "%s (segment %u)", failure, segmentId);
        }
        m_inFlightAudio.reset();
        sendNextAudioLocked();
    }
    m_audioCv.notify_all();
}

bool NetworkClient::waitForQueuedAudio(std::chrono::seconds timeout, bool allowPeerEofAfterDrain) {
    std::unique_lock lock(m_audioMutex);
    const auto drained = [&] { return !m_inFlightAudio && m_pendingAudio.empty(); };
    const auto deadline = SteadyClock::now() + timeout;
    while (timeout > std::chrono::seconds::zero() && m_connected && !drained()) {
        // Once the last capture block ends, the drain owns the same timers as live capture.
        discardExpiredAudioLocked(SteadyClock::now());
        const auto now = SteadyClock::now();
        if (expireInFlightAudioLocked(now) || !m_connected || drained()) break;
        if (now >= deadline) return false;

        auto next = deadline;
        if (!m_pendingAudio.empty()) next = (std::min)(next, m_pendingAudio.front().expires);
        if (m_inFlightAudio) next = (std::min)(next, m_audioDeadline);
        m_audioCv.wait_until(lock, next);
    }
    return drained() && !m_audioDropped &&
        (m_connected || (allowPeerEofAfterDrain && m_audioCapacity.has_value()));
}

void NetworkClient::discardExpiredAudioLocked(std::chrono::steady_clock::time_point now) {
    while (!m_pendingAudio.empty() && m_pendingAudio.front().expires <= now) {
        const auto& expired = m_pendingAudio.front();
        const bool staged = m_stagedAudio == expired.id;
        if (staged) {
            const auto packet = wire::encodeControl(wire::ControlKind::StageDiscard, expired.id);
            sendBytes(packet.data(), packet.size());
            m_stagedAudio.reset();
        }
        traceAudioFlow("expired", expired.id, expired.samples.size(), now, expired.expires - kAudioQueueLifetime);
        pcLogf(PcLogLevel::Warning, "Network", "Audio segment %u expired before %s",
               expired.id, staged ? "commit" : "sending");
        m_pendingSamples -= expired.samples.size();
        m_pendingAudio.pop_front();
        m_expiredAudio = true;
        m_audioDropped = true;
    }
}

const char* NetworkClient::checkAudioProblem() {
    std::lock_guard lock(m_audioMutex);
    const auto now = std::chrono::steady_clock::now();
    discardExpiredAudioLocked(now);
    if (expireInFlightAudioLocked(now)) {
        return "Phone did not complete the audio request";
    }
    if (m_expiredAudio) {
        m_expiredAudio = false;
        return "Audio expired while waiting for the phone";
    }
    return std::exchange(m_audioFailure, nullptr);
}

bool NetworkClient::expireInFlightAudioLocked(SteadyClock::time_point now) {
    if (!m_connected || !m_inFlightAudio || now < m_audioDeadline) return false;
    traceAudioFlow("timeout", *m_inFlightAudio, 0, now, now);
    m_connected = false;
    shutdown(m_impl->socket, SD_BOTH);
    m_audioCv.notify_all();
    return true;
}

void NetworkClient::setTextCallback(TextCallback callback) {
    std::lock_guard lock(m_callbackMutex);
    m_textCallback = std::move(callback);
}

void NetworkClient::setErrorCallback(ErrorCallback callback) {
    std::lock_guard lock(m_callbackMutex);
    m_errorCallback = std::move(callback);
}

void NetworkClient::setAudioFlowObserver(AudioFlowObserver observer) {
    std::lock_guard lock(m_audioMutex);
    m_audioFlowObserver = std::move(observer);
}

void NetworkClient::receiveThread() {
    uint8_t headerBuf[wire::headerSize];
    const char* disconnectReason = "receiver stopped";
    int socketError = 0;
    const auto readAll = [&](std::span<uint8_t> out) {
        while (!out.empty()) {
            if (!m_running || !m_connected) return false;
            fd_set readable;
            FD_ZERO(&readable);
            FD_SET(m_impl->socket, &readable);
            timeval idleWait{0, 250000};
            const int ready = select(0, &readable, nullptr, nullptr, &idleWait);
            if (ready == 0) continue;
            if (ready == SOCKET_ERROR) {
                socketError = WSAGetLastError();
                disconnectReason = "select failed";
                return false;
            }
            if (!m_running || !m_connected) return false;
            const int n = recv(m_impl->socket, reinterpret_cast<char*>(out.data()),
                               static_cast<int>(out.size()), 0);
            if (n == 0) {
                disconnectReason = "peer closed the connection";
                return false;
            }
            if (n == SOCKET_ERROR) {
                socketError = WSAGetLastError();
                disconnectReason = "recv failed";
                return false;
            }
            out = out.subspan(static_cast<size_t>(n));
        }
        return true;
    };
    while (m_running && m_connected) {
        if (!readAll(headerBuf)) break;
        const auto header = wire::decodeHeader(wire::asBytes(headerBuf));
        if (!header || header->type == static_cast<uint8_t>(MessageType::Audio) ||
            header->type == static_cast<uint8_t>(MessageType::StagedAudio)) {
            disconnectReason = "invalid inbound header";
            break;
        }
        std::vector<uint8_t> payload(header->length);
        if (!readAll(payload)) break;
        if (header->type == static_cast<uint8_t>(MessageType::Config)) {
            const auto control = wire::decodeControl(*header, wire::asBytes(payload));
            if (control && control->kind == wire::ControlKind::CapacityReply) {
                {
                    std::lock_guard lock(m_audioMutex);
                    if (m_awaitingCapacity) m_audioCapacity = control->value;
                    m_awaitingCapacity = false;
                }
                m_audioCv.notify_all();
            } else if (control && control->kind == wire::ControlKind::PreferredCapacityReply) {
                {
                    std::lock_guard lock(m_audioMutex);
                    if (m_connected && m_awaitingPreferredCapacity) {
                        if (SteadyClock::now() < m_configurationDeadline && control->value &&
                            control->value < m_audioCapacity.value_or(0)) {
                            m_preferredAudioCapacity = control->value;
                            pcLogf(PcLogLevel::Info, "Network", "Device preferred audio samples=%u", control->value);
                        }
                        m_awaitingPreferredCapacity = false;
                    }
                }
                m_audioCv.notify_all();
            } else if (control && control->kind == wire::ControlKind::StageReply) {
                {
                    std::lock_guard lock(m_audioMutex);
                    if (m_connected && m_awaitingStage && SteadyClock::now() < m_configurationDeadline) {
                        m_stageNegotiated = true;
                        pcLog(PcLogLevel::Info, "Network", "One-slot audio staging enabled");
                    }
                    m_awaitingStage = false;
                }
                m_audioCv.notify_all();
            } else if (control && control->kind == wire::ControlKind::NoText) {
                pcLogf(PcLogLevel::Info, "Network", "Phone returned no text for segment %u", control->value);
                finishQueuedAudio(control->value, "no_text");
            } else if (control && control->kind == wire::ControlKind::Accepted) {
                std::lock_guard lock(m_audioMutex);
                if (expireInFlightAudioLocked(SteadyClock::now())) break;
                if (m_connected && m_requestedTerminalDetails && m_inFlightAudio == control->value && !m_inFlightAccepted) {
                    m_inFlightAccepted = true;
                    const auto now = SteadyClock::now();
                    traceAudioFlow("accepted", control->value, 0, now, now);
                    if (m_stageNegotiated) sendNextAudioLocked();
                }
            } else if (auto profile = wire::decodeProfileOffer(*header, wire::asBytes(payload))) {
                std::lock_guard lock(m_audioMutex);
                if (m_connected && m_awaitingProfile) {
                    pcLogf(PcLogLevel::Info, "Network",
                           "Device profile backend=%s width=%u context_tokens=%u max_new_tokens=%u",
                           profile->backend.c_str(), profile->modelWidth, profile->contextTokens, profile->maxNewTokens);
                    m_profileOffer = std::move(*profile);
                    m_awaitingProfile = false;
                }
            } else if (auto rejection = wire::decodeAudioRejection(*header, wire::asBytes(payload))) {
                const auto notice = audioFailureNotice(rejection->reason);
                finishQueuedAudio(rejection->segmentId, notice.outcome, notice.message);
            }
            continue;
        }
        if (header->type != static_cast<uint8_t>(MessageType::Text)) continue;
        auto message = wire::decodeText(*header, wire::asBytes(payload));
        if (!message) {
            disconnectReason = "invalid inbound text";
            break;
        }
        {
            std::lock_guard lock(m_audioMutex);
            if (!m_connected || expireInFlightAudioLocked(SteadyClock::now())) break;
            if (m_audioCapacity && (!message->hasSegmentId() || m_inFlightAudio != message->segment_id)) {
                continue;
            }
            if (m_audioCapacity) {
                // The on-time reply owns this request through the publication callback.
                m_audioDeadline = (SteadyClock::time_point::max)();
            }
            if (message->hasSegmentId()) auditAudioFlow("reply_available", message->segment_id, 0);
        }
        TextResult result{std::move(message->text), emotionToString(message->emotion),
                          message->event == AudioEvent::Speech ? "Speech" : "Other",
                          message->segment_id, true};
        TextCallback callback;
        { std::lock_guard lock(m_callbackMutex); callback = m_textCallback; }
        if (callback) callback(result);
        if (message->hasSegmentId()) finishQueuedAudio(message->segment_id, "text");
    }
    {
        std::lock_guard lock(m_audioMutex);
        m_connected = false;
    }
    m_audioCv.notify_all();
    if (m_running) {
        ErrorCallback callback;
        { std::lock_guard lock(m_callbackMutex); callback = m_errorCallback; }
        pcLogf(PcLogLevel::Warning, "Network", "Connection lost or invalid frame: %s (socket error %d)",
               disconnectReason, socketError);
        if (callback) callback("Connection lost");
    }
}

bool NetworkClient::sendBytes(const uint8_t* data, size_t len) {
    std::lock_guard lock(m_sendMutex);
    if (!m_connected || m_impl->socket == INVALID_SOCKET) return false;
    while (len) {
        const int sent = send(m_impl->socket, reinterpret_cast<const char*>(data), static_cast<int>(len), 0);
        if (sent <= 0) {
            m_connected = false;
            shutdown(m_impl->socket, SD_BOTH);
            return false;
        }
        data += sent;
        len -= static_cast<size_t>(sent);
    }
    return true;
}

}
