#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>

#include "../../src/common/wire_codec.h"
#include "../../src/pc/network/client.h"

#include <array>
#include <cstdio>
#include <future>
#include <stdexcept>

namespace {
using namespace stt;
using namespace std::chrono_literals;

void expect(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

struct Winsock {
    Winsock() {
        WSADATA data{};
        expect(WSAStartup(MAKEWORD(2, 2), &data) == 0, "WSAStartup");
    }
    ~Winsock() { WSACleanup(); }
};

struct Socket {
    explicit Socket(SOCKET socket) : handle(socket) {
        expect(handle != INVALID_SOCKET, "create or accept socket");
    }
    Socket(const Socket&) = delete;
    Socket& operator=(const Socket&) = delete;
    ~Socket() { closesocket(handle); }
    SOCKET handle;
};

bool readable(SOCKET socket, long ms) {
    fd_set set;
    FD_ZERO(&set);
    FD_SET(socket, &set);
    timeval timeout{ms / 1000, (ms % 1000) * 1000};
    const int result = select(0, &set, nullptr, nullptr, &timeout);
    expect(result != SOCKET_ERROR, "select");
    return result != 0;
}

void readAll(SOCKET socket, std::span<uint8_t> data) {
    while (!data.empty()) {
        const int n = recv(socket, reinterpret_cast<char*>(data.data()), static_cast<int>(data.size()), 0);
        expect(n > 0, "receive complete frame");
        data = data.subspan(static_cast<size_t>(n));
    }
}

void sendAll(SOCKET socket, std::span<const uint8_t> data) {
    while (!data.empty()) {
        const int n = send(socket, reinterpret_cast<const char*>(data.data()), static_cast<int>(data.size()), 0);
        expect(n > 0, "send complete frame");
        data = data.subspan(static_cast<size_t>(n));
    }
}

struct Frame {
    MessageHeader header;
    wire::Packet payload;
};

Frame receiveFrame(SOCKET socket) {
    std::array<uint8_t, wire::headerSize> bytes{};
    readAll(socket, bytes);
    const auto header = wire::decodeHeader(wire::asBytes(bytes));
    expect(header.has_value(), "decode frame header");
    expect(header->length <= 1024, "unexpected frame size");
    Frame frame{*header, wire::Packet(header->length)};
    readAll(socket, frame.payload);
    return frame;
}

void receiveProbe(SOCKET socket) {
    const auto frame = receiveFrame(socket);
    const auto control = wire::decodeControl(frame.header, wire::asBytes(frame.payload));
    expect(control && control->kind == wire::ControlKind::CapacityRequest && control->value == 0,
           "first frame must be capacity probe");
}

void receiveAudio(SOCKET socket, uint32_t id, const std::vector<float>& samples) {
    const auto frame = receiveFrame(socket);
    const auto audio = wire::decodeAudio(frame.header, wire::asBytes(frame.payload));
    expect(audio && audio->isFinal() && audio->hasSegmentId() && !audio->isCancel() &&
           audio->sample_rate == 16000 && audio->channels == 1 &&
           audio->segment_id == id && audio->samples == samples, "unexpected final audio frame");
}

void sendText(SOCKET socket, uint32_t id, const char* text) {
    const auto bytes = wire::encodeText(text, Emotion::Neutral, AudioEvent::Speech,
                                        FLAG_FINAL | FLAG_HAS_SEGMENT_ID, id);
    expect(bytes.has_value(), "encode text reply");
    sendAll(socket, *bytes);
}

void expectClose(SOCKET socket) {
    char byte{};
    expect(recv(socket, &byte, 1, 0) == 0, "extra frame or missing client shutdown");
}

void runConnectRecoveryCase(const char* silentHost = nullptr, int silentPort = 0) {
    Socket listener(socket(AF_INET, SOCK_STREAM, IPPROTO_TCP));
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    expect(bind(listener.handle, reinterpret_cast<const sockaddr*>(&address), sizeof(address)) == 0,
           "bind TCP recovery peer without listening");
    int length = sizeof(address);
    expect(getsockname(listener.handle, reinterpret_cast<sockaddr*>(&address), &length) == 0, "TCP recovery port");
    NetworkClient client;
    size_t opens = 0;
    client.setAudioFlowObserver([&](const char* event, uint64_t epoch, uint32_t, size_t) {
        if (std::string_view(event) == "connection_opened") {
            expect(epoch == 1, "failed TCP connection must not consume an epoch");
            ++opens;
        }
    });
    const auto start = std::chrono::steady_clock::now();
    expect(!client.connect(silentHost ? silentHost : "127.0.0.1",
                           silentHost ? silentPort : ntohs(address.sin_port), false),
           "unavailable TCP connection must fail");
    if (silentHost) {
        const auto elapsed = std::chrono::steady_clock::now() - start;
        expect(elapsed >= 2500ms && elapsed < 5s, "silent TCP peer must hit the bounded connection deadline");
        std::printf("Silent TCP peer connection wait: %lld ms\n",
                    static_cast<long long>(std::chrono::duration_cast<std::chrono::milliseconds>(elapsed).count()));
    }
    expect(!client.isConnected() && opens == 0, "failed TCP connection must remain unpublished");
    expect(listen(listener.handle, 1) == 0, "listen after connection failure");
    expect(client.connect("127.0.0.1", ntohs(address.sin_port), false) && opens == 1,
           "same client can establish a fresh TCP connection after failure");
    expect(readable(listener.handle, 2000), "recovered TCP peer was never connected");
    Socket peer(accept(listener.handle, nullptr, nullptr));
    const DWORD timeout = 2000;
    expect(setsockopt(peer.handle, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<const char*>(&timeout), sizeof(timeout)) == 0,
           "bound the peer shutdown observation");
    client.disconnect();
    expectClose(peer.handle);
}

enum class Preference { Off, Valid, AboveCapacity, Late };

void runStagingCase(bool supported, bool expires, bool lateReply = false) {
    Socket listener(socket(AF_INET, SOCK_STREAM, IPPROTO_TCP));
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    expect(bind(listener.handle, reinterpret_cast<const sockaddr*>(&address), sizeof(address)) == 0, "bind staging peer");
    expect(listen(listener.handle, 1) == 0, "listen staging peer");
    int length = sizeof(address);
    expect(getsockname(listener.handle, reinterpret_cast<sockaddr*>(&address), &length) == 0, "staging peer port");
    const std::vector<float> first(4800, 0.5f), second(4800, 0.25f);
    auto peer = std::async(std::launch::async, [&] {
        expect(readable(listener.handle, 5000), "open staging session");
        Socket socket(accept(listener.handle, nullptr, nullptr));
        const DWORD timeout = 6000;
        expect(setsockopt(socket.handle, SOL_SOCKET, SO_RCVTIMEO,
                          reinterpret_cast<const char*>(&timeout), sizeof(timeout)) == 0, "set peer timeout");
        const auto expectControl = [&](wire::ControlKind kind, uint32_t value = 0) {
            const auto frame = receiveFrame(socket.handle);
            const auto control = wire::decodeControl(frame.header, wire::asBytes(frame.payload));
            expect(control && control->kind == kind && control->value == value, "staging control frame");
        };
        receiveProbe(socket.handle);
        sendAll(socket.handle, wire::encodeControl(wire::ControlKind::CapacityReply, 128000));
        expectControl(wire::ControlKind::ProfileRequest);
        expectControl(wire::ControlKind::TerminalDetailsRequest);
        expectControl(wire::ControlKind::StageRequest);
        if (supported) sendAll(socket.handle, wire::encodeControl(wire::ControlKind::StageReply, 1));
        // receiveFrame bounds ordinary control-test packets. Compare the exact audio bytes here.
        const auto expectAudioBytes = [&](const wire::Packet& bytes) {
            wire::Packet received(bytes.size());
            readAll(socket.handle, received);
            expect(received == bytes, "staged or ordinary PCM bytes");
        };
        expectAudioBytes(*wire::encodeAudio(first, 16000, 1, FLAG_FINAL | FLAG_HAS_SEGMENT_ID, 81));
        if (lateReply) sendAll(socket.handle, wire::encodeControl(wire::ControlKind::StageReply, 1));
        expect(!readable(socket.handle, 40), "wait for Accepted before staging");
        sendAll(socket.handle, wire::encodeControl(wire::ControlKind::Accepted, 81));
        if (supported) {
            expectAudioBytes(*wire::encodeStagedAudio(second, 82));
            expect(!readable(socket.handle, 40), "no commit before the first terminal");
            if (expires) std::this_thread::sleep_for(4100ms);
        } else {
            expect(!readable(socket.handle, 40), "old peer receives no staged audio");
        }
        sendText(socket.handle, 81, "first");
        if (supported) {
            expectControl(expires ? wire::ControlKind::StageDiscard : wire::ControlKind::StageCommit, 82);
        } else {
            expectAudioBytes(*wire::encodeAudio(second, 16000, 1, FLAG_FINAL | FLAG_HAS_SEGMENT_ID, 82));
        }
        if (!expires) sendText(socket.handle, 82, "second");
        expectClose(socket.handle);
    });
    NetworkClient client;
    std::vector<uint32_t> ids;
    client.setTextCallback([&](const TextResult& reply) { ids.push_back(reply.segment_id); });
    expect(client.connect("127.0.0.1", ntohs(address.sin_port), true, false, true), "connect opt-in client");
    expect(client.sendFinalAudio({first, second}, 81), "queue stages");
    expect(client.waitForQueuedAudio(6s) == !expires, "original lifetime applies to staged head");
    client.disconnect();
    peer.get();
    expect(ids == (expires ? std::vector<uint32_t>{81} : std::vector<uint32_t>{81, 82}), "terminal order");
}

void runCase(bool negotiated, bool expires = false, bool rejects = false,
             Preference preference = Preference::Off, bool eofAfterTerminal = false) {
    constexpr uint32_t first = 301;
    const uint32_t capacity = preference == Preference::Off ? 4u : 128000u;
    const std::vector<std::vector<float>> chunks{{0.25f, -0.5f, 1.f, -1.f}, {-0.75f}, {0.125f, 0.5f}};
    Socket listener(socket(AF_INET, SOCK_STREAM, IPPROTO_TCP));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    expect(bind(listener.handle, reinterpret_cast<const sockaddr*>(&addr), sizeof(addr)) == 0, "bind loopback");
    expect(listen(listener.handle, 1) == 0, "listen");
    int addrSize = sizeof(addr);
    expect(getsockname(listener.handle, reinterpret_cast<sockaddr*>(&addr), &addrSize) == 0, "get ephemeral port");

    std::promise<void> queuedExpiry;
    auto expiryBeforeReply = queuedExpiry.get_future();
    auto peer = std::async(std::launch::async, [&] {
        expect(readable(listener.handle, 5000), "client connect timed out");
        Socket socket(accept(listener.handle, nullptr, nullptr));
        const DWORD timeout = 5000;
        expect(setsockopt(socket.handle, SOL_SOCKET, SO_RCVTIMEO,
                          reinterpret_cast<const char*>(&timeout), sizeof(timeout)) == 0 &&
               setsockopt(socket.handle, SOL_SOCKET, SO_SNDTIMEO,
                          reinterpret_cast<const char*>(&timeout), sizeof(timeout)) == 0,
               "set bounded peer I/O timeouts");
        receiveProbe(socket.handle);
        if (!negotiated) {
            // Legacy phones consume and ignore unknown Config frames.
            receiveAudio(socket.handle, first, chunks[0]);
            sendText(socket.handle, first, "legacy");
        } else {
            sendAll(socket.handle, wire::encodeControl(wire::ControlKind::CapacityReply, capacity));
            const auto profileRequest = receiveFrame(socket.handle);
            const auto profileControl = wire::decodeControl(profileRequest.header,
                                                            wire::asBytes(profileRequest.payload));
            expect(profileControl && profileControl->kind == wire::ControlKind::ProfileRequest,
                   "request optional profile after PCM negotiation");
            const auto detailRequest = receiveFrame(socket.handle);
            const auto detailControl = wire::decodeControl(detailRequest.header,
                                                           wire::asBytes(detailRequest.payload));
            expect(detailControl && detailControl->kind == wire::ControlKind::TerminalDetailsRequest,
                   "request optional detailed terminal events");
            if (preference != Preference::Off) {
                const auto request = receiveFrame(socket.handle);
                const auto control = wire::decodeControl(request.header, wire::asBytes(request.payload));
                expect(control && control->kind == wire::ControlKind::PreferredCapacityRequest,
                       "request optional preferred capacity after PCM negotiation");
                if (preference != Preference::Late) {
                    const auto value = preference == Preference::Valid ? 99999u : capacity + 1;
                    sendAll(socket.handle, wire::encodeControl(wire::ControlKind::PreferredCapacityReply, value));
                }
            }
            if (!expires) {
                const auto profile = wire::encodeProfileOffer({"qwen3_asr_ar1_qnn", 1024, 128, 64});
                expect(profile.has_value(), "encode profile offer");
                sendAll(socket.handle, *profile);
            }
            receiveAudio(socket.handle, first, chunks[0]);
            if (preference == Preference::Late) {
                sendAll(socket.handle, wire::encodeControl(wire::ControlKind::PreferredCapacityReply, 99999));
            }
            if (!rejects) {
                sendAll(socket.handle, wire::encodeControl(wire::ControlKind::Accepted, first + 99));
                sendAll(socket.handle, wire::encodeControl(wire::ControlKind::Accepted, first));
                sendAll(socket.handle, wire::encodeControl(wire::ControlKind::Accepted, first));
            }
            if (expires) {
                expect(expiryBeforeReply.wait_for(5s) == std::future_status::ready,
                       "draining client did not expire queued audio while peer withheld the final reply");
                expect(!readable(socket.handle, 0), "queued audio sent without an acknowledgement");
                sendText(socket.handle, first, "first");
                expectClose(socket.handle);
                return;
            }
            expect(!readable(socket.handle, 60), "Accepted released the next chunk before a terminal response");
            if (rejects) {
                sendAll(socket.handle, wire::encodeAudioRejection({first + 99, wire::AudioFailure::Capacity}));
            } else {
                sendAll(socket.handle, wire::encodeControl(wire::ControlKind::NoText, first + 99));
            }
            expect(!readable(socket.handle, 60), "wrong NoText ID released in-flight chunk");
            if (rejects) {
                sendAll(socket.handle, wire::encodeAudioRejection({first, wire::AudioFailure::Busy}));
            } else {
                sendAll(socket.handle, wire::encodeControl(wire::ControlKind::NoText, first));
            }

            receiveAudio(socket.handle, first + 1, chunks[1]);
            expect(!readable(socket.handle, 60), "next chunk sent before Text acknowledgement");
            sendText(socket.handle, first, "stale");
            expect(!readable(socket.handle, 60), "wrong Text ID released in-flight chunk");
            sendText(socket.handle, first + 1, "second");

            receiveAudio(socket.handle, first + 2, chunks[2]);
            sendText(socket.handle, first + 2, "third");
        }
        if (eofAfterTerminal) expect(shutdown(socket.handle, SD_SEND) == 0, "half close after final terminal");
        expectClose(socket.handle);
    });

    std::exception_ptr clientFailure;
    try {
        std::vector<TextResult> results;
        std::promise<TextResult> legacyReply;
        auto legacyResult = legacyReply.get_future();
        std::promise<void> disconnected;
        auto peerEof = disconnected.get_future();
        NetworkClient client;
        if (eofAfterTerminal) client.setErrorCallback([&](const std::string&) { disconnected.set_value(); });
        if (expires) {
            client.setAudioFlowObserver([&](const char* event, uint64_t, uint32_t id, size_t) {
                if (id == first + 1 && std::string_view(event) == "expired") queuedExpiry.set_value();
            });
        }
        client.setTextCallback([&](const TextResult& result) {
            results.push_back(result);
            if (!negotiated && results.size() == 1) legacyReply.set_value(result);
        });
        expect(client.connect("127.0.0.1", ntohs(addr.sin_port), true, preference != Preference::Off), "client connect");
        if (negotiated) {
            const auto expected = preference == Preference::Valid ? std::optional{99999u} : std::nullopt;
            expect(client.audioCapacity() == capacity, "negotiated physical sample capacity");
            expect(client.preferredAudioCapacity() == expected, "planning preference before first audio");
            expect(client.sendFinalAudio(chunks, first), "queue negotiated chunks");
            if (eofAfterTerminal) {
                expect(peerEof.wait_for(5s) == std::future_status::ready, "observed peer EOF timed out");
                expect(!client.waitForQueuedAudio(0s), "ordinary wait still requires an open link");
                expect(client.waitForQueuedAudio(0s, true), "shutdown accepts EOF after all terminal replies");
            } else {
                expect(client.waitForQueuedAudio(expires ? 7s : 5s) == (!expires && !rejects),
                       "completion must distinguish acknowledged and expired batches");
            }
            expect(client.preferredAudioCapacity() == expected, "late preference must not change current planning");
            const auto profile = client.profileOffer();
            if (expires) {
                expect(!profile, "PCM-only peer continues without profile");
            } else if (rejects) {
                const char* notice = client.checkAudioProblem();
                expect(notice && std::string_view(notice) == "Phone audio queue is full",
                       "matching rejection surfaces its reason, mismatched rejection did not");
                expect(client.checkAudioProblem() == nullptr, "rejection notice reported once");
            } else {
                expect(profile && profile->backend == "qwen3_asr_ar1_qnn" &&
                       profile->modelWidth == 1024 && profile->contextTokens == 128 && profile->maxNewTokens == 64,
                       "record the initialized backend and model budget");
            }
            if (expires) {
                expect(client.checkAudioProblem() != nullptr, "report queued expiry");
                expect(client.checkAudioProblem() == nullptr, "report queued expiry only once");
            } else {
                expect(!client.sendFinalAudio({std::vector<float>(capacity + 1)}, first - 1),
                       "reject oversized chunk");
            }
            expect(!client.waitForQueuedAudio(0s), "a dropped batch cannot pass connection drain");
        } else {
            expect(!client.audioCapacity(), "legacy peer must not have capacity");
            expect(!client.sendFinalAudio(chunks, first), "reject split send without negotiation");
            expect(client.sendFinalAudio({chunks[0]}, first), "legacy single frame send");
            expect(legacyResult.wait_for(5s) == std::future_status::ready, "legacy text callback timed out");
        }
        client.disconnect(); // Join the receiver before inspecting callback results.
        expect(!client.profileOffer(), "disconnect clears profile identity");
        expect(!client.preferredAudioCapacity(), "disconnect clears preferred capacity");
        if (expires) {
            expect(results.size() == 1 && results[0].segment_id == first,
                   "expired chunks must not produce later text callbacks");
        } else if (negotiated) {
            expect(results.size() == 2 && results[0].success && results[0].segment_id == first + 1 &&
                   results[0].text == "second" && results[1].success &&
                   results[1].segment_id == first + 2 && results[1].text == "third",
                   "expected only ordered Text callbacks; NoText and stale Text must be silent");
        } else {
            expect(results.size() == 1 && results[0].success && results[0].segment_id == first &&
                   results[0].text == "legacy", "legacy Text callback");
        }
    } catch (...) {
        clientFailure = std::current_exception();
    }
    // The client receiver has joined and the peer cannot outlive captured state.
    if (clientFailure) {
        try { peer.get(); }
        catch (const std::exception& error) { std::fprintf(stderr, "Peer: %s\n", error.what()); }
        std::rethrow_exception(clientFailure);
    }
    peer.get();
}

void runTerminalDeadlineCase(bool draining) {
    Socket listener(socket(AF_INET, SOCK_STREAM, IPPROTO_TCP));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    expect(bind(listener.handle, reinterpret_cast<const sockaddr*>(&addr), sizeof(addr)) == 0, "bind loopback");
    expect(listen(listener.handle, 1) == 0, "listen for late terminal case");
    int addrSize = sizeof(addr);
    expect(getsockname(listener.handle, reinterpret_cast<sockaddr*>(&addr), &addrSize) == 0, "get ephemeral port");
    const std::vector<float> samples{0.25f, 0.5f};
    auto peer = std::async(std::launch::async, [&] {
        expect(readable(listener.handle, 5000), "late-terminal client connect timed out");
        Socket socket(accept(listener.handle, nullptr, nullptr));
        const DWORD timeout = 5000;
        expect(setsockopt(socket.handle, SOL_SOCKET, SO_RCVTIMEO,
                          reinterpret_cast<const char*>(&timeout), sizeof(timeout)) == 0,
               "set bounded peer reads");
        receiveProbe(socket.handle);
        sendAll(socket.handle, wire::encodeControl(wire::ControlKind::CapacityReply, 4));
        receiveFrame(socket.handle); // Profile request
        receiveFrame(socket.handle); // Terminal details request
        receiveAudio(socket.handle, 301, samples);
        if (draining) {
            expect(readable(socket.handle, 33000), "drain did not close by the in-flight deadline");
        } else {
            std::this_thread::sleep_for(30500ms);
            sendText(socket.handle, 301, "late final");
        }
        expectClose(socket.handle);
    });
    size_t publications = 0;
    size_t timeouts = 0;
    NetworkClient client;
    client.setTextCallback([&](const TextResult&) { ++publications; });
    client.setAudioFlowObserver([&](const char* event, uint64_t, uint32_t id, size_t) {
        if (std::string_view(event) == "timeout" && id == 301) ++timeouts;
    });
    expect(client.connect("127.0.0.1", ntohs(addr.sin_port)), "connect late-terminal client");
    expect(client.sendFinalAudio({samples}, 301), "send final audio for late-terminal case");
    // Without a drain waiter, the receiver must reject the late reply on its own.
    const bool complete = draining && client.waitForQueuedAudio(35s);
    peer.get();
    client.disconnect();
    expect(!complete && publications == 0 && timeouts == 1,
           "late final must time out without producing a publishable callback");
}
} // namespace

int main(int argc, char** argv) {
    try {
        Winsock winsock;
        if (argc == 4 && std::string_view(argv[1]) == "--connect-deadline") {
            runConnectRecoveryCase(argv[2], std::stoi(argv[3]));
            std::puts("TCP deadline preserves retry on the same client");
            return 0;
        }
        if (argc == 2 && std::string_view(argv[1]) == "--drain-expiry") {
            runCase(true, true);
            std::puts("Drain expires queued audio before the peer sends its terminal reply");
            return 0;
        }
        if (argc == 2 && std::string_view(argv[1]) == "--drain-timeout") {
            runTerminalDeadlineCase(true);
            std::puts("Drain timed out the in-flight request without a final reply");
            return 0;
        }
        if (argc == 2 && std::string_view(argv[1]) == "--late-terminal") {
            runTerminalDeadlineCase(false);
            std::puts("Late negotiated final timed out without publication");
            return 0;
        }
        runConnectRecoveryCase();
        std::puts("Connection refusal preserves retry on the same client");
        runCase(true);
        std::puts("Negotiated capacity: Accepted keeps pacing, matching NoText/Text complete ordered chunks");
        runCase(false);
        std::puts("Legacy capacity: ignored probe, one final audio frame passed");
        runCase(true, true);
        std::puts("Queued audio expires without sending after a delayed acknowledgement");
        runCase(true, false, true);
        std::puts("Detailed rejection keeps pacing, ignores stale IDs, and fails the drain");
        runCase(true, false, false, Preference::Valid);
        runCase(true, false, false, Preference::AboveCapacity);
        runCase(true, false, false, Preference::Late);
        std::puts("Opt-in planning cap is independent of the hard cap; invalid and late replies are ignored");
        runCase(true, false, false, Preference::Off, true);
        std::puts("Shutdown reports a fully acknowledged tail even after observed peer EOF");
        runStagingCase(false, false);
        runStagingCase(false, false, true);
        runStagingCase(true, false);
        runStagingCase(true, true);
        std::puts("Opt-in stage preserves old peers, ordered commit, and original queue expiry");
        return 0;
    } catch (const std::exception& error) {
        std::fprintf(stderr, "network capacity regression: %s\n", error.what());
        return 1;
    }
}
