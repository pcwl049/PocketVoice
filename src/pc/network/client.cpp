#include "client.h"
#include "../pc_logger.h"
#include "../../common/wire_codec.h"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <winsock2.h>
#include <ws2tcpip.h>

#pragma comment(lib, "ws2_32.lib")

namespace stt {

struct NetworkClient::Impl {
    SOCKET socket = INVALID_SOCKET;
    bool winsockReady = false;
};

NetworkClient::NetworkClient() : m_impl(std::make_unique<Impl>()) {}

NetworkClient::~NetworkClient() {
    disconnect();
    if (m_impl->winsockReady) WSACleanup();
}

bool NetworkClient::connect(const std::string& host, int port) {
    disconnect();
    m_host = host;
    m_port = port;
    
    WSADATA wsaData;
    if (!m_impl->winsockReady && WSAStartup(MAKEWORD(2, 2), &wsaData) != 0) {
        pcLog(PcLogLevel::Error, "Network", "WSAStartup failed");
        return false;
    }
    
    m_impl->winsockReady = true;
    m_impl->socket = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (m_impl->socket == INVALID_SOCKET) {
        pcLog(PcLogLevel::Error, "Network", "Failed to create socket");
        return false;
    }
    
    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    inet_pton(AF_INET, host.c_str(), &addr.sin_addr);
    
    pcLogf(PcLogLevel::Info, "Network", "Connecting to %s:%d", host.c_str(), port);
    
    if (::connect(m_impl->socket, (sockaddr*)&addr, sizeof(addr)) == SOCKET_ERROR) {
        pcLogf(PcLogLevel::Error, "Network", "Connection failed: %d", WSAGetLastError());
        closesocket(m_impl->socket);
        m_impl->socket = INVALID_SOCKET;
        return false;
    }
    
    m_connected = true;
    m_running = true;
    m_receiveThread = std::thread(&NetworkClient::receiveThread, this);
    
    pcLogf(PcLogLevel::Info, "Network", "Connected to %s:%d", host.c_str(), port);
    return true;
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

void NetworkClient::setTextCallback(TextCallback callback) {
    std::lock_guard lock(m_callbackMutex);
    m_textCallback = std::move(callback);
}

void NetworkClient::setErrorCallback(ErrorCallback callback) {
    std::lock_guard lock(m_callbackMutex);
    m_errorCallback = std::move(callback);
}

void NetworkClient::receiveThread() {
    uint8_t headerBuf[wire::headerSize];
    const auto readAll = [&](std::span<uint8_t> out) {
        while (!out.empty()) {
            const int n = recv(m_impl->socket, reinterpret_cast<char*>(out.data()),
                               static_cast<int>(out.size()), 0);
            if (n <= 0) return false;
            out = out.subspan(static_cast<size_t>(n));
        }
        return true;
    };
    while (m_running && m_connected) {
        if (!readAll(headerBuf)) break;
        const auto header = wire::decodeHeader(wire::asBytes(headerBuf));
        if (!header || header->type == static_cast<uint8_t>(MessageType::Audio)) break;
        std::vector<uint8_t> payload(header->length);
        if (!readAll(payload)) break;
        if (header->type != static_cast<uint8_t>(MessageType::Text)) continue;
        auto message = wire::decodeText(*header, wire::asBytes(payload));
        if (!message) break;
        TextResult result{std::move(message->text), emotionToString(message->emotion),
                          message->event == AudioEvent::Speech ? "Speech" : "Other",
                          message->segment_id, true};
        TextCallback callback;
        { std::lock_guard lock(m_callbackMutex); callback = m_textCallback; }
        if (callback) callback(result);
    }
    m_connected = false;
    if (m_running) {
        ErrorCallback callback;
        { std::lock_guard lock(m_callbackMutex); callback = m_errorCallback; }
        pcLog(PcLogLevel::Warning, "Network", "Connection lost or invalid frame");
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
