#include "network.h"
#include "wire_codec.h"

#include <arpa/inet.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <cassert>
#include <chrono>
#include <condition_variable>
#include <mutex>
#include <span>
#include <string_view>
#include <vector>

using namespace std::chrono_literals;
using namespace stt;

namespace {

std::mutex eofMutex;
std::condition_variable eofReached;
unsigned eofCount = 0;

void waitForEofRead(unsigned count) {
    std::unique_lock lock(eofMutex);
    assert(eofReached.wait_for(lock, 3s, [&] { return eofCount >= count; }));
}

struct Socket {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    ~Socket() { close(fd); }
};

sockaddr_in loopback(uint16_t port) {
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    address.sin_port = htons(port);
    return address;
}

uint16_t testPort() {
    Socket socket;
    auto address = loopback(0);
    socklen_t size = sizeof(address);
    assert(bind(socket.fd, reinterpret_cast<const sockaddr*>(&address), size) == 0);
    assert(getsockname(socket.fd, reinterpret_cast<sockaddr*>(&address), &size) == 0);
    return ntohs(address.sin_port);
}

void connectTo(const Socket& socket, uint16_t port) {
    auto address = loopback(port);
    const timeval timeout{3, 0};
    assert(setsockopt(socket.fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0);
    assert(connect(socket.fd, reinterpret_cast<const sockaddr*>(&address), sizeof(address)) == 0);
}

void sendAudio(const Socket& socket, uint32_t segment, uint8_t flags, bool withId = true) {
    if (withId) flags |= FLAG_HAS_SEGMENT_ID;
    auto packet = wire::encodeAudio({}, 16000, 1, flags, segment);
    assert(packet);
    std::span<const uint8_t> remaining{*packet};
    while (!remaining.empty()) {
        auto size = send(socket.fd, remaining.data(), remaining.size(), MSG_NOSIGNAL);
        assert(size > 0);
        remaining = remaining.subspan(static_cast<size_t>(size));
    }
}

void readAll(const Socket& socket, std::span<uint8_t> out) {
    while (!out.empty()) {
        auto size = recv(socket.fd, out.data(), out.size(), 0);
        assert(size > 0);
        out = out.subspan(static_cast<size_t>(size));
    }
}

void expectText(const Socket& socket, uint32_t segment) {
    std::array<uint8_t, wire::headerSize> bytes{};
    readAll(socket, bytes);
    const auto header = wire::decodeHeader(wire::asBytes(bytes));
    assert(header);
    std::vector<uint8_t> body(header->length);
    readAll(socket, body);
    const auto message = wire::decodeText(*header, wire::asBytes(body));
    assert(message && message->segment_id == segment && message->text == "ok");
}

void expectClosed(const Socket& socket) {
    char byte;
    assert(recv(socket.fd, &byte, 1, 0) == 0);
}

}  // namespace

int __android_log_print(int, const char*, const char* format, ...) {
    if (std::string_view(format).starts_with("Client write side closed; waiting for ")) {
        std::lock_guard lock(eofMutex);
        ++eofCount;
        eofReached.notify_all();
    }
    return 0;
}

int main() {
    std::mutex mutex;
    std::condition_variable received;
    std::vector<AudioData> jobs;
    bool holdOldReader = true;
    NetworkServer server;
    server.setAudioCallback([&](AudioData audio) {
        std::unique_lock lock(mutex);
        const bool hold = audio.segment_id == 10 && holdOldReader;
        jobs.push_back(std::move(audio));
        received.notify_all();
        if (hold) assert(received.wait_for(lock, 5s, [&] { return !holdOldReader; }));
    });
    const auto job = [&](size_t index, uint32_t segment) {
        std::unique_lock lock(mutex);
        assert(received.wait_for(lock, 3s, [&] { return jobs.size() > index; }));
        assert(jobs[index].segment_id == segment);
        return jobs[index];
    };

    const auto port = testPort();
    assert(server.start(port));
    Socket original;
    connectTo(original, port);
    sendAudio(original, 3, FLAG_FINAL);
    const auto cancelled = job(0, 3);
    sendAudio(original, 3, FLAG_CANCEL);
    sendAudio(original, 3, FLAG_FINAL);
    const auto reused = job(1, 3);
    assert(!cancelled.request_active->load());
    assert(!server.sendText("ok", "", "", cancelled));
    assert(server.sendText("ok", "", "", reused));
    sendAudio(original, 3, FLAG_CANCEL);
    expectText(original, 3);

    sendAudio(original, 4, FLAG_FINAL);
    sendAudio(original, 5, FLAG_FINAL);
    const auto firstFinal = job(2, 4);
    const auto lastFinal = job(3, 5);
    assert(shutdown(original.fd, SHUT_WR) == 0);
    waitForEofRead(1);
    assert(server.sendText("ok", "", "", lastFinal));
    expectText(original, 5);
    assert(server.sendText("ok", "", "", firstFinal));
    expectText(original, 4);
    expectClosed(original);

    Socket retiring;
    connectTo(retiring, port);
    sendAudio(retiring, 10, FLAG_FINAL);
    const auto old = job(4, 10);
    sendAudio(retiring, 11, FLAG_FINAL);
    Socket replacement;
    connectTo(replacement, port);
    // Shutdown proves the accept thread retired the old socket while its
    // reader is blocked in the callback with a second frame already queued.
    expectClosed(retiring);
    {
        std::lock_guard lock(mutex);
        holdOldReader = false;
    }
    received.notify_all();
    sendAudio(replacement, 10, FLAG_FINAL);
    const auto current = job(5, 10);
    assert(!old.request_active->load());
    assert(!server.sendText("ok", "", "", old));
    assert(server.sendText("ok", "", "", current));
    expectText(replacement, 10);

    sendAudio(replacement, 12, FLAG_FINAL);
    const auto empty = job(6, 12);
    sendAudio(replacement, 0, FLAG_FINAL, false);
    const auto legacy = job(7, 0);
    sendAudio(replacement, 0, FLAG_FINAL);
    const auto explicitZero = job(8, 0);
    sendAudio(replacement, 0, FLAG_CANCEL, false);
    sendAudio(replacement, 13, FLAG_FINAL);
    const auto stopped = job(9, 13);
    assert(!legacy.request_active->load());
    assert(explicitZero.request_active->load());
    assert(server.sendText("ok", "", "", explicitZero));
    expectText(replacement, 0);
    assert(server.sendText("", "", "", empty));
    assert(shutdown(replacement.fd, SHUT_WR) == 0);
    waitForEofRead(2);
    server.stop();
    assert(!stopped.request_active->load());
    expectClosed(replacement);
}
