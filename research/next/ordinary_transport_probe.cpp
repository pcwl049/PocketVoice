#include "network.h"
#include "wire_codec.h"

#include <chrono>
#include <csignal>
#include <iostream>
#include <string>
#include <thread>
#include <unistd.h>

namespace {
volatile std::sig_atomic_t stopRequested = 0;

void requestStop(int) {
    stopRequested = 1;
}
}

int main() {
    using namespace std::chrono_literals;
    std::signal(SIGTERM, requestStop);
    std::signal(SIGINT, requestStop);

    stt::NetworkServer server;
    server.setAudioCapacity(0);
    stt::wire::ProfileOffer profile{};
    profile.backend = "transport_fixture";
    if (!server.setProfileOffer(profile)) return 2;
    server.setAudioCallback([&](stt::AudioData request) {
        if (request.is_cancel) return;
        const bool accepted = server.acceptAudio(request);
        std::this_thread::sleep_for(80ms);
        const bool sent = server.sendText("transport fixture " + std::to_string(request.segment_id),
                                          "NEUTRAL", "Speech", request);
        std::cout << "segment=" << request.segment_id << " samples=" << request.samples.size()
                  << " accepted=" << accepted << " sent=" << sent << std::endl;
    });
    if (!server.start(27000)) return 3;
    std::cout << "ready pid=" << getpid() << std::endl;
    const auto deadline = std::chrono::steady_clock::now() + 370s;
    while (!stopRequested && std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(100ms);
    }
    server.stop();
    std::cout << "stopped" << std::endl;
}
