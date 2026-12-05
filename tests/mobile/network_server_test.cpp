#include "audio_job_queue.h"
#include "network.h"
#include "wire_codec.h"

#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cassert>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <fstream>
#include <future>
#include <mutex>
#include <span>
#include <string_view>
#include <thread>
#include <vector>

using namespace std::chrono_literals;
using namespace stt;

namespace {

std::mutex eofMutex;
std::condition_variable eofReached;
unsigned eofCount = 0;

#ifdef STT_TEST_SHORT_WRITE
struct ShortWrite {
    std::mutex mutex;
    std::condition_variable entered;
    bool prefixSent = false;
    bool sendingRemainder = false;
    pid_t writerTid = 0;
    int fd = -1;
};

thread_local ShortWrite* injectedWrite = nullptr;
constexpr size_t prefixBytes = 4;
#endif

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

void sendPacket(const Socket& socket, std::span<const uint8_t> remaining) {
    while (!remaining.empty()) {
        auto size = send(socket.fd, remaining.data(), remaining.size(), MSG_NOSIGNAL);
        assert(size > 0);
        remaining = remaining.subspan(static_cast<size_t>(size));
    }
}

void sendAudio(const Socket& socket, uint32_t segment, uint8_t flags, bool withId = true) {
    if (withId) flags |= FLAG_HAS_SEGMENT_ID;
    auto packet = wire::encodeAudio({}, 16000, 1, flags, segment);
    assert(packet);
    sendPacket(socket, *packet);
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

void expectControl(const Socket& socket, wire::ControlKind kind, uint32_t value) {
    std::array<uint8_t, wire::headerSize> bytes{};
    readAll(socket, bytes);
    const auto header = wire::decodeHeader(wire::asBytes(bytes));
    assert(header);
    std::vector<uint8_t> body(header->length);
    readAll(socket, body);
    const auto message = wire::decodeControl(*header, wire::asBytes(body));
    assert(message && message->kind == kind && message->value == value);
}

void expectProfile(const Socket& socket) {
    std::array<uint8_t, wire::headerSize> bytes{};
    readAll(socket, bytes);
    const auto header = wire::decodeHeader(wire::asBytes(bytes));
    assert(header);
    std::vector<uint8_t> body(header->length);
    readAll(socket, body);
    const auto profile = wire::decodeProfileOffer(*header, wire::asBytes(body));
    assert(profile && profile->backend == "qwen3_asr_ar1_qnn" &&
           profile->modelWidth == 1024 && profile->contextTokens == 128 && profile->maxNewTokens == 64);
}

void expectRejection(const Socket& socket, uint32_t id, wire::AudioFailure reason) {
    std::array<uint8_t, wire::headerSize> bytes{};
    readAll(socket, bytes);
    const auto header = wire::decodeHeader(wire::asBytes(bytes));
    assert(header && header->length == wire::audioRejectionSize);
    std::array<uint8_t, wire::audioRejectionSize> payload{};
    readAll(socket, payload);
    const auto rejection = wire::decodeAudioRejection(*header, wire::asBytes(payload));
    assert(rejection && rejection->segmentId == id && rejection->reason == reason);
}

void expectClosed(const Socket& socket) {
    char byte;
    assert(recv(socket.fd, &byte, 1, 0) == 0);
}

#ifdef STT_TEST_SHORT_WRITE
bool waitingInSend(pid_t tid, int fd, size_t bytes) {
    const auto until = std::chrono::steady_clock::now() + 2s;
    const std::string path = "/proc/self/task/" + std::to_string(tid) + "/syscall";
    do {
        std::ifstream state(path);
        long syscallNumber;
        unsigned long socket, address, count;
        if (state >> syscallNumber >> std::hex >> socket >> address >> count) {
            if ((syscallNumber == SYS_sendto
#ifdef SYS_send
                 || syscallNumber == SYS_send
#endif
                ) && socket == static_cast<unsigned long>(fd) && count == bytes) return true;
        }
        std::this_thread::sleep_for(5ms);
    } while (std::chrono::steady_clock::now() < until);
    return false;
}

void expectBlockedWriterRetirement(bool stopServer) {
    AudioJobQueue queue(1);
    NetworkServer server;
    server.setAudioCapacity(128000);
    server.setAudioCallback([&](AudioData audio) { assert(queue.tryPush(std::move(audio))); });
    const auto port = testPort();
    assert(server.start(port));

    Socket original;
    const int smallBuffer = 4096;
    assert(setsockopt(original.fd, SOL_SOCKET, SO_RCVBUF, &smallBuffer, sizeof(smallBuffer)) == 0);
    connectTo(original, port);
    sendAudio(original, 71, FLAG_FINAL);
    AudioData old;
    assert(queue.waitPop(old));

    const std::string oldText(256 * 1024, 'o');
    const auto expectedOld = wire::encodeText(oldText, Emotion::Unknown, AudioEvent::Unknown, FLAG_HAS_SEGMENT_ID, 71);
    assert(expectedOld);
    ShortWrite injection;
    auto writer = std::async(std::launch::async, [&] {
        injectedWrite = &injection;
        const bool sent = server.sendText(oldText, "", "", old);
        injectedWrite = nullptr;
        return sent;
    });
    std::vector<uint8_t> received(prefixBytes);
    readAll(original, received);
    assert(std::equal(received.begin(), received.end(), expectedOld->begin()));
    pid_t writerTid;
    int writerFd;
    {
        std::unique_lock lock(injection.mutex);
        assert(injection.entered.wait_for(lock, 3s, [&] { return injection.sendingRemainder; }));
        writerTid = injection.writerTid;
        writerFd = injection.fd;
    }
    assert(waitingInSend(writerTid, writerFd, expectedOld->size() - prefixBytes));
    assert(writer.wait_for(0s) == std::future_status::timeout);

    const auto before = std::chrono::steady_clock::now();
    Socket replacement;
    if (stopServer) {
        auto stopped = std::async(std::launch::async, [&] { server.stop(); });
        assert(stopped.wait_for(3s) == std::future_status::ready);
        stopped.get();
        assert(server.setProfileOffer({"qwen3_asr_ar1_qnn", 1024, 128, 64}));
        assert(server.start(port));
    }
    connectTo(replacement, port);
    sendPacket(replacement, wire::encodeControl(wire::ControlKind::CapacityRequest, 0));
    expectControl(replacement, wire::ControlKind::CapacityReply, 128000);
    assert(writer.wait_for(3s) == std::future_status::ready && !writer.get());
    const auto elapsed = std::chrono::steady_clock::now() - before;

    std::array<uint8_t, 4096> pending{};
    while (true) {
        const auto count = recv(original.fd, pending.data(), pending.size(), 0);
        if (count < 0 && errno == EINTR) continue;
        if (count == 0 || (count < 0 && errno == ECONNRESET)) break;
        assert(count > 0);
        received.insert(received.end(), pending.begin(), pending.begin() + count);
    }
    assert(received.size() >= prefixBytes && received.size() < expectedOld->size());
    assert(std::equal(received.begin(), received.end(), expectedOld->begin()));

    if (stopServer) {
        sendPacket(replacement, wire::encodeControl(wire::ControlKind::ProfileRequest, 0));
        expectProfile(replacement);
    }
    sendAudio(replacement, 71, FLAG_FINAL);
    AudioData fresh;
    assert(queue.waitPop(fresh));
    assert(fresh.connection_generation != old.connection_generation);
    assert(!server.sendText("ok", "", "", old));
    assert(server.sendText("ok", "", "", fresh));
    assert(!server.sendText("ok", "", "", fresh));
    const auto expected = wire::encodeText("ok", Emotion::Unknown, AudioEvent::Unknown, FLAG_HAS_SEGMENT_ID, 71);
    assert(expected);
    std::vector<uint8_t> actual(expected->size());
    readAll(replacement, actual);
    assert(actual == *expected);
    assert(shutdown(replacement.fd, SHUT_WR) == 0);
    expectClosed(replacement);
    server.stop();
    printf("blocked-writer %s: observed %zu-byte send in kernel; old prefix %zu/%zu bytes; "
           "exact new frame; reconnect readiness %lld us\n", stopServer ? "stop/restart" : "reconnect",
           expectedOld->size() - prefixBytes, received.size(), expectedOld->size(),
           static_cast<long long>(std::chrono::duration_cast<std::chrono::microseconds>(elapsed).count()));
}
#endif

void expectStagedAudioBoundaries() {
    AudioJobQueue queue(1);
    NetworkServer server;
    server.setAudioCapacity(128000);
    server.setStagedAudioEnabled(true);
    server.setAudioCallback([&](AudioData audio) { assert(queue.tryPush(std::move(audio))); });
    const auto port = testPort();
    assert(server.start(port));
    const auto request = [&](const Socket& client, wire::ControlKind kind, uint32_t value = 0) {
        sendPacket(client, wire::encodeControl(kind, value));
    };
    const auto negotiate = [&](const Socket& client) {
        connectTo(client, port);
        request(client, wire::ControlKind::CapacityRequest);
        expectControl(client, wire::ControlKind::CapacityReply, 128000);
        request(client, wire::ControlKind::TerminalDetailsRequest);
        request(client, wire::ControlKind::StageRequest);
        expectControl(client, wire::ControlKind::StageReply, 1);
    };
    const std::vector<float> pcm(4800, 0.25f);
    const auto stage = [&](const Socket& client, uint32_t id) {
        auto packet = wire::encodeStagedAudio(pcm, id);
        assert(packet);
        sendPacket(client, *packet);
    };
    const auto barrier = [&](const Socket& client) {
        request(client, wire::ControlKind::CapacityRequest);
        expectControl(client, wire::ControlKind::CapacityReply, 128000);
        assert(queue.size() == 0);
    };
    {
        Socket client;
        negotiate(client);
        sendAudio(client, 61, FLAG_FINAL);
        AudioData first;
        assert(queue.waitPop(first));
        assert(server.acceptAudio(first));
        expectControl(client, wire::ControlKind::Accepted, 61);
        stage(client, 62);
        barrier(client);
        assert(server.finishAudio(first));
        expectControl(client, wire::ControlKind::NoText, 61);
        request(client, wire::ControlKind::StageCommit, 62);
        AudioData second;
        assert(queue.waitPop(second));
        assert(second.segment_id == 62 && second.samples == pcm && second.is_final);
        assert(server.sendText("ok", "", "", second));
        expectText(client, 62);
        stage(client, 63);
        request(client, wire::ControlKind::StageDiscard, 63);
        barrier(client);
        request(client, wire::ControlKind::StageCommit, 63);
        expectRejection(client, 63, wire::AudioFailure::StageUnavailable);
        barrier(client);
    }
    {
        Socket client;
        negotiate(client);
        stage(client, 63);
        barrier(client);
        assert(shutdown(client.fd, SHUT_WR) == 0);
        expectClosed(client);
    }
    {
        Socket replacement;
        negotiate(replacement);
        request(replacement, wire::ControlKind::StageCommit, 63);
        expectRejection(replacement, 63, wire::AudioFailure::StageUnavailable);
        assert(queue.size() == 0);
    }
    {
        Socket client;
        negotiate(client);
        stage(client, 63);
        barrier(client);
        std::this_thread::sleep_for(4100ms);
        request(client, wire::ControlKind::StageCommit, 63);
        expectRejection(client, 63, wire::AudioFailure::StageUnavailable);
        request(client, wire::ControlKind::StageDiscard, 63);
        stage(client, 66);
        request(client, wire::ControlKind::StageCommit, 66);
        AudioData current;
        assert(queue.waitPop(current));
        assert(current.segment_id == 66 && current.samples == pcm);
        assert(server.sendText("ok", "", "", current));
        expectText(client, 66);
    }
    {
        Socket client;
        negotiate(client);
        sendAudio(client, 64, FLAG_FINAL);
        AudioData active;
        assert(queue.waitPop(active));
        stage(client, 65);
        request(client, wire::ControlKind::StageCommit, 65);
        expectRejection(client, 65, wire::AudioFailure::Busy);
        assert(active.request_active->load() && queue.size() == 0);
        assert(server.finishAudio(active));
        expectControl(client, wire::ControlKind::NoText, 64);
    }
    {
        Socket client;
        negotiate(client);
        const auto packet = wire::encodeStagedAudio(pcm, 67);
        assert(packet);
        const timeval timeout{6, 0};
        assert(setsockopt(client.fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0);
        sendPacket(client, std::span(*packet).first(wire::headerSize + 4));
        expectClosed(client);
        assert(queue.size() == 0);
    }
    server.stop();
}

void expectBoundedQueueAcceptance() {
    AudioJobQueue queue(1);
    NetworkServer server;
    std::mutex mutex;
    std::condition_variable received;
    uint32_t lastQueued = 0;
    server.setAudioCallback([&](AudioData audio) {
        const auto id = audio.segment_id;
        if (!queue.tryPush(std::move(audio))) {
            assert(server.rejectAudio(audio, wire::AudioFailure::Busy));
            return;
        }
        std::lock_guard lock(mutex);
        lastQueued = id;
        received.notify_all();
    });
    const auto waitForQueue = [&](uint32_t id) {
        std::unique_lock lock(mutex);
        assert(received.wait_for(lock, 3s, [&] { return lastQueued == id; }));
    };
    const auto port = testPort();
    assert(server.start(port));
    Socket client;
    connectTo(client, port);
    sendPacket(client, wire::encodeControl(wire::ControlKind::CapacityRequest, 0));
    expectControl(client, wire::ControlKind::CapacityReply, 0);
    sendPacket(client, wire::encodeControl(wire::ControlKind::TerminalDetailsRequest, 0));

    sendAudio(client, 21, FLAG_FINAL);
    waitForQueue(21);
    AudioData working;
    assert(queue.waitPop(working) && working.segment_id == 21);
    assert(server.acceptAudio(working));
    expectControl(client, wire::ControlKind::Accepted, 21);

    sendAudio(client, 22, FLAG_FINAL);
    waitForQueue(22);
    sendAudio(client, 23, FLAG_FINAL);
    expectRejection(client, 23, wire::AudioFailure::Busy);
    sendAudio(client, 22, FLAG_CANCEL);
    sendAudio(client, 24, FLAG_FINAL);
    waitForQueue(24);
    assert(server.sendText("ok", "", "", working));
    expectText(client, 21);

    assert(queue.waitPop(working) && working.segment_id == 24);
    assert(server.acceptAudio(working));
    expectControl(client, wire::ControlKind::Accepted, 24);
    assert(server.finishAudio(working));
    expectControl(client, wire::ControlKind::NoText, 24);
    assert(shutdown(client.fd, SHUT_WR) == 0);
    expectClosed(client);
    server.stop();
}

void expectBusyStopDiscardsOldSession() {
    AudioJobQueue queue(1);
    NetworkServer server;
    std::promise<std::shared_ptr<std::atomic<bool>>> queued;
    auto queuedActive = queued.get_future();
    server.setAudioCallback([&](AudioData audio) {
        const auto id = audio.segment_id;
        auto active = audio.request_active;
        assert(queue.tryPush(std::move(audio)));
        if (id == 42) queued.set_value(std::move(active));
    });
    const auto port = testPort();
    assert(server.start(port));
    Socket client;
    connectTo(client, port);
    sendPacket(client, wire::encodeControl(wire::ControlKind::CapacityRequest, 0));
    expectControl(client, wire::ControlKind::CapacityReply, 0);
    sendPacket(client, wire::encodeControl(wire::ControlKind::TerminalDetailsRequest, 0));

    // Hold the in-flight job where a synchronous recognizer would still be running.
    std::promise<void> finishDecode;
    auto release = finishDecode.get_future();
    AudioData oldJob;
    std::thread worker([&] {
        assert(queue.waitPop(oldJob) && oldJob.segment_id == 41);
        assert(server.acceptAudio(oldJob));
        assert(release.wait_for(3s) == std::future_status::ready);
        assert(!oldJob.request_active->load());
        assert(!server.sendText("ok", "", "", oldJob));
        assert(!server.finishAudio(oldJob));
        AudioData pending;
        assert(!queue.waitPop(pending));
    });
    sendAudio(client, 41, FLAG_FINAL);
    expectControl(client, wire::ControlKind::Accepted, 41);
    sendAudio(client, 42, FLAG_FINAL);
    assert(queuedActive.wait_for(3s) == std::future_status::ready);
    const auto pending = queuedActive.get();
    assert(pending->load() && queue.size() == 1);

    queue.cancel();
    server.stop();
    assert(queue.size() == 0 && !pending->load());
    expectClosed(client);
    finishDecode.set_value();
    worker.join();

    std::promise<AudioData> nextJob;
    auto next = nextJob.get_future();
    server.setAudioCallback([&](AudioData audio) { nextJob.set_value(std::move(audio)); });
    assert(server.start(port));
    Socket replacement;
    connectTo(replacement, port);
    sendAudio(replacement, 41, FLAG_FINAL);
    assert(next.wait_for(3s) == std::future_status::ready);
    const auto current = next.get();
    assert(current.segment_id == oldJob.segment_id && current.connection_generation != oldJob.connection_generation);
    assert(!server.sendText("ok", "", "", oldJob));
    assert(server.sendText("ok", "", "", current));
    expectText(replacement, 41);
    server.stop();
    expectClosed(replacement);
}

}  // namespace

#ifdef STT_TEST_SHORT_WRITE
extern "C" ssize_t __real_send(int fd, const void* bytes, size_t count, int flags);

extern "C" ssize_t __wrap_send(int fd, const void* bytes, size_t count, int flags) {
    if (!injectedWrite) return __real_send(fd, bytes, count, flags);
    if (!injectedWrite->prefixSent) {
        const int smallBuffer = 4096;
        assert(count > prefixBytes);
        assert(setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &smallBuffer, sizeof(smallBuffer)) == 0);
        const auto sent = __real_send(fd, bytes, prefixBytes, flags);
        assert(sent == static_cast<ssize_t>(prefixBytes));
        injectedWrite->prefixSent = true;
        return sent;
    }
    {
        std::lock_guard lock(injectedWrite->mutex);
        injectedWrite->writerTid = static_cast<pid_t>(syscall(SYS_gettid));
        injectedWrite->fd = fd;
        injectedWrite->sendingRemainder = true;
    }
    injectedWrite->entered.notify_one();
    return __real_send(fd, bytes, count, flags);
}
#endif

extern "C" int __android_log_print(int, const char*, const char* format, ...) {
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
    server.setAudioCapacity(128000, 99999);
    assert(server.setProfileOffer({"qwen3_asr_ar1_qnn", 1024, 128, 64}));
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
    sendPacket(original, wire::encodeControl(wire::ControlKind::PreferredCapacityRequest, 0));
    sendPacket(original, wire::encodeControl(wire::ControlKind::ProfileRequest, 0));
    sendAudio(original, 3, FLAG_FINAL);
    const auto cancelled = job(0, 3);
    sendAudio(original, 3, FLAG_CANCEL);
    sendAudio(original, 3, FLAG_FINAL);
    const auto reused = job(1, 3);
    assert(!cancelled.request_active->load());
    assert(!server.acceptAudio(cancelled));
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
    sendPacket(retiring, wire::encodeControl(wire::ControlKind::CapacityRequest, 0));
    expectControl(retiring, wire::ControlKind::CapacityReply, 128000);
    sendPacket(retiring, wire::encodeControl(wire::ControlKind::PreferredCapacityRequest, 0));
    expectControl(retiring, wire::ControlKind::PreferredCapacityReply, 99999);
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
    assert(!server.acceptAudio(old));
    assert(!server.finishAudio(old));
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

    assert(server.start(port));
    Socket negotiated;
    connectTo(negotiated, port);
    server.setAudioCapacity(0);
    sendPacket(negotiated, wire::encodeControl(wire::ControlKind::CapacityRequest, 0));
    expectControl(negotiated, wire::ControlKind::CapacityReply, 0);
    sendPacket(negotiated, wire::encodeControl(wire::ControlKind::PreferredCapacityRequest, 0));
    expectControl(negotiated, wire::ControlKind::PreferredCapacityReply, 0);
    sendPacket(negotiated, wire::encodeControl(wire::ControlKind::ProfileRequest, 0));
    expectProfile(negotiated);
    sendAudio(negotiated, 14, FLAG_FINAL);
    const auto cancelledV1 = job(10, 14);
    sendAudio(negotiated, 14, FLAG_CANCEL);
    sendAudio(negotiated, 15, FLAG_FINAL);
    const auto noTextV1 = job(11, 15);
    sendAudio(negotiated, 16, FLAG_FINAL);
    const auto textV1 = job(12, 16);
    sendPacket(negotiated, wire::encodeControl(wire::ControlKind::TerminalDetailsRequest, 0));
    sendAudio(negotiated, 17, FLAG_FINAL);
    const auto busy = job(13, 17);
    sendAudio(negotiated, 18, FLAG_FINAL);
    const auto recovery = job(14, 18);
    assert(!server.finishAudio(cancelledV1));
    assert(shutdown(negotiated.fd, SHUT_WR) == 0);
    waitForEofRead(3);
    assert(!server.acceptAudio(noTextV1));
    assert(server.rejectAudio(noTextV1, wire::AudioFailure::InvalidAudio));
    expectControl(negotiated, wire::ControlKind::NoText, 15);
    assert(!server.finishAudio(noTextV1));
    assert(server.sendText("ok", "", "", textV1));
    assert(!server.finishAudio(textV1));
    expectText(negotiated, 16);
    assert(server.rejectAudio(busy, wire::AudioFailure::Busy));
    expectRejection(negotiated, 17, wire::AudioFailure::Busy);
    assert(!server.rejectAudio(busy, wire::AudioFailure::Busy));
    assert(!server.acceptAudio(busy));
    assert(server.acceptAudio(recovery));
    assert(recovery.request_active->load());
    assert(!server.acceptAudio(recovery));
    expectControl(negotiated, wire::ControlKind::Accepted, 18);
    assert(server.sendText("ok", "", "", recovery));
    expectText(negotiated, 18);
    expectClosed(negotiated);
    server.stop();
    expectBoundedQueueAcceptance();
    expectStagedAudioBoundaries();
    expectBusyStopDiscardsOldSession();
#ifdef STT_TEST_SHORT_WRITE
    expectBlockedWriterRetirement(false);
    expectBlockedWriterRetirement(true);
#endif
}
