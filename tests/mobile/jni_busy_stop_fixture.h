#pragma once

// Compile the production JNI entry points into the host test. Only model calls
// and Android logging are replaced by the surrounding dispatcher fixture.
#include "jni_bridge.cpp"

#include <arpa/inet.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <cassert>
#include <future>

namespace {

using namespace std::chrono_literals;
namespace wire = stt::wire;

std::mutex decodeMutex;
std::condition_variable decodeChanged;
bool blockDecode = false;
bool decodeEntered = false;
bool releaseDecode = false;
thread_local bool blockedDecodeResult = false;
std::mutex startupMutex;
std::condition_variable startupChanged;
bool holdStartup = false;
bool startupEntered = false;
bool releaseStartup = false;
bool failStartup = false;
std::atomic<int> readinessLogCount{0};
std::atomic<int> listenerLogCount{0};

bool controlledStartup() {
    std::unique_lock lock(startupMutex);
    if (!holdStartup) return true;
    startupEntered = true;
    startupChanged.notify_all();
    assert(startupChanged.wait_for(lock, 5s, [] { return releaseStartup; }));
    holdStartup = false;
    return !failStartup;
}

void busyStopDecode() {
    std::unique_lock lock(decodeMutex);
    blockedDecodeResult = blockDecode;
    if (!blockDecode) return;
    decodeEntered = true;
    decodeChanged.notify_all();
    assert(decodeChanged.wait_for(lock, 5s, [] { return releaseDecode; }));
}

struct Client {
    int fd = socket(AF_INET, SOCK_STREAM, 0);

    explicit Client(uint32_t expectedCapacity = 128000) {
        assert(fd >= 0);
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        address.sin_port = htons(27000);
        const timeval timeout{3, 0};
        assert(setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0);
        assert(connect(fd, reinterpret_cast<const sockaddr*>(&address), sizeof(address)) == 0);
        sendPacket(wire::encodeControl(wire::ControlKind::CapacityRequest, 0));
        expectControl(wire::ControlKind::CapacityReply, expectedCapacity);
        sendPacket(wire::encodeControl(wire::ControlKind::TerminalDetailsRequest, 0));
    }

    ~Client() { close(fd); }

    void sendPacket(std::span<const uint8_t> bytes) const {
        while (!bytes.empty()) {
            const auto count = send(fd, bytes.data(), bytes.size(), MSG_NOSIGNAL);
            assert(count > 0);
            bytes = bytes.subspan(count);
        }
    }

    void sendAudio(uint32_t id) const {
        const std::vector<float> samples(stt::minimumRecognitionSamples, 0.1f);
        const auto packet = wire::encodeAudio(samples, 16000, 1, stt::FLAG_FINAL | stt::FLAG_HAS_SEGMENT_ID, id);
        assert(packet);
        sendPacket(*packet);
    }

    void read(std::span<uint8_t> bytes) const {
        while (!bytes.empty()) {
            const auto count = recv(fd, bytes.data(), bytes.size(), 0);
            assert(count > 0);
            bytes = bytes.subspan(count);
        }
    }

    std::pair<stt::MessageHeader, std::vector<uint8_t>> receive() const {
        std::array<uint8_t, wire::headerSize> bytes{};
        read(bytes);
        const auto header = wire::decodeHeader(wire::asBytes(bytes));
        assert(header && header->length < 1024);
        std::vector<uint8_t> body(header->length);
        read(body);
        return std::pair{*header, std::move(body)};
    }

    void expectControl(wire::ControlKind kind, uint32_t value) const {
        const auto [header, body] = receive();
        const auto message = wire::decodeControl(header, wire::asBytes(body));
        assert(message && message->kind == kind && message->value == value);
    }

    void expectText(uint32_t id) const {
        const auto [header, body] = receive();
        const auto message = wire::decodeText(header, wire::asBytes(body));
        assert(message && message->segment_id == id && message->text == "CPU");
    }

    void expectClosed() const {
        char byte;
        assert(recv(fd, &byte, 1, 0) == 0);
    }
};

void startJniWorker() {
    Java_com_stt_mobile_MainActivity_nativeStart(nullptr, nullptr);
    const auto deadline = TimingClock::now() + 3s;
    while (getStatusString() != "running" && TimingClock::now() < deadline) {
        std::this_thread::sleep_for(1ms);
    }
    assert(g_serverReady && getStatusString() == "running");
}

void runStartupLifecycle(const std::string& modelPath, bool fail, bool failWhileStopping = false,
                         uint32_t expectedCapacity = 128000) {
    g_modelDir = modelPath;
    holdStartup = true;
    failStartup = fail || failWhileStopping;
    Java_com_stt_mobile_MainActivity_nativeStart(nullptr, nullptr);
    {
        std::unique_lock lock(startupMutex);
        assert(startupChanged.wait_for(lock, 3s, [] { return startupEntered; }));
    }
    assert(getStatusString() == "starting" && !g_serverReady);
    std::future<void> stop;
    if (!fail) {
        stop = std::async(std::launch::async, [] {
            Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
        });
        const auto deadline = TimingClock::now() + 2s;
        while (g_running && TimingClock::now() < deadline) std::this_thread::sleep_for(1ms);
        assert(!g_running && !g_serverReady);
        assert(stop.wait_for(0s) == std::future_status::timeout);
    }
    {
        std::lock_guard lock(startupMutex);
        releaseStartup = true;
    }
    startupChanged.notify_all();
    if (fail) {
        const auto deadline = TimingClock::now() + 2s;
        while (g_starting && TimingClock::now() < deadline) std::this_thread::sleep_for(1ms);
        assert(getStatusString() == "error: engine init failed" && !g_serverReady);
        Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
    } else {
        assert(stop.wait_for(3s) == std::future_status::ready);
        stop.get();
        assert(getStatusString() == "stopped" && !g_serverReady);
    }
    startJniWorker();
    Client client(expectedCapacity);
    Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
    client.expectClosed();
    assert(getStatusString() == "stopped");
}

void runBindFailure(const std::string& modelPath) {
    g_modelDir = modelPath;
    const int occupied = socket(AF_INET, SOCK_STREAM, 0);
    assert(occupied >= 0);
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    address.sin_port = htons(27000);
    assert(bind(occupied, reinterpret_cast<const sockaddr*>(&address), sizeof(address)) == 0);
    assert(listen(occupied, 1) == 0);

    Java_com_stt_mobile_MainActivity_nativeStart(nullptr, nullptr);
    const auto deadline = TimingClock::now() + 3s;
    while (g_starting && TimingClock::now() < deadline) std::this_thread::sleep_for(1ms);
    assert(getStatusString() == "error: server start failed" && !g_serverReady);
    Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
    close(occupied);
    startJniWorker();
    Client client;
    Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
    client.expectClosed();
}

void runStopAfterBind(const std::string& modelPath) {
    g_modelDir = modelPath;
    std::unique_lock lock(g_stopMutex);
    Java_com_stt_mobile_MainActivity_nativeStart(nullptr, nullptr);
    const auto deadline = TimingClock::now() + 3s;
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    address.sin_port = htons(27000);
    bool listening = false;
    while (!listening && TimingClock::now() < deadline) {
        const int connection = socket(AF_INET, SOCK_STREAM, 0);
        assert(connection >= 0);
        listening = connect(connection, reinterpret_cast<const sockaddr*>(&address), sizeof(address)) == 0;
        close(connection);
        if (!listening) std::this_thread::sleep_for(1ms);
    }
    assert(listening && getStatusString() == "starting");
    // Apply the cancellation intent under the same mutex used by native STOP.
    g_running = false;
    lock.unlock();
    g_stopCv.notify_all();
    Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
    assert(readinessLogCount == 0 && getStatusString() == "stopped");
    startJniWorker();
    Client client;
    assert(readinessLogCount == 1);
    Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
    client.expectClosed();
}

void runBusyStop(const std::string& modelPath, bool warm, bool decodeTimeout = false) {
    g_modelDir = modelPath;
    if (decodeTimeout) Java_com_stt_mobile_MainActivity_nativeEnableDecodeWatchdog(nullptr, nullptr);
    startJniWorker();
    Client old;
    if (decodeTimeout) {
        assert(Java_com_stt_mobile_MainActivity_nativeStopOverdueDecode(nullptr, nullptr, 1) == 0);
    }
    if (warm) {
        old.sendAudio(40);
        old.expectControl(wire::ControlKind::Accepted, 40);
        old.expectText(40);
    }

    {
        std::lock_guard lock(decodeMutex);
        blockDecode = true;
    }
    old.sendAudio(41);
    old.expectControl(wire::ControlKind::Accepted, 41);
    {
        std::unique_lock lock(decodeMutex);
        assert(decodeChanged.wait_for(lock, 3s, [] { return decodeEntered; }));
    }
    old.sendAudio(42);
    old.sendAudio(43);
    // A Busy reply for C proves B reached the only waiting slot while A is blocked.
    const auto [header, body] = old.receive();
    const auto rejected = wire::decodeAudioRejection(header, wire::asBytes(body));
    assert(rejected && rejected->segmentId == 43 && rejected->reason == wire::AudioFailure::Busy);

    if (decodeTimeout) {
        assert(Java_com_stt_mobile_MainActivity_nativeStopOverdueDecode(nullptr, nullptr, 10'000) == 0);
        std::this_thread::sleep_for(2ms);
        assert(Java_com_stt_mobile_MainActivity_nativeStopOverdueDecode(nullptr, nullptr, 1) >= 1);
        // Closure must precede both ordinary STOP and release of the blocked inference.
        old.expectClosed();
        assert(Java_com_stt_mobile_MainActivity_nativeStopOverdueDecode(nullptr, nullptr, 1) == 0);
    }

    auto stop = std::async(std::launch::async, [] {
        Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
    });
    old.expectClosed();
    assert(stop.wait_for(0s) == std::future_status::timeout);
    {
        std::lock_guard lock(decodeMutex);
        releaseDecode = true;
        blockDecode = false;
    }
    decodeChanged.notify_all();
    assert(stop.wait_for(3s) == std::future_status::ready);
    stop.get();
    assert(getStatusString() == "stopped");

    startJniWorker();
    Client replacement;
    replacement.sendAudio(41);
    replacement.expectControl(wire::ControlKind::Accepted, 41);
    replacement.expectText(41);
    Java_com_stt_mobile_MainActivity_nativeStop(nullptr, nullptr);
    replacement.expectClosed();
}

}  // namespace
