#include "audio_job_queue.h"
#include "stt_engine.h"
#include "text_postprocess.h"
#include "wire_codec.h"

#include <atomic>
#include <chrono>
#include <csignal>
#include <iostream>
#include <mutex>
#include <string_view>
#include <thread>
#include <unistd.h>
#include <utility>

namespace {
volatile std::sig_atomic_t stopRequested = 0;

void requestStop(int) {
    stopRequested = 1;
}
}

int main(int argc, char** argv) {
    using namespace std::chrono_literals;
    using Clock = std::chrono::steady_clock;
    if (argc != 4) {
        std::cerr << "Expected: MODEL_DIR APK_LIB_DIR CAPACITY_0_128000_OR_160000\n";
        return 2;
    }
    const std::string_view requested(argv[3]);
    if (requested != "0" && requested != "128000" && requested != "160000") return 2;
    const uint32_t capacity = requested == "0" ? 0 : requested == "128000" ? 128000 : 160000;
    std::signal(SIGTERM, requestStop);
    std::signal(SIGINT, requestStop);

    const auto initStart = Clock::now();
    stt::SttEngine engine;
    if (!engine.init(argv[1], argv[2]) || engine.backendName() != "sensevoice_qnn") return 3;
    const auto origin = Clock::now();
    stt::NetworkServer server;
    server.setAudioCapacity(capacity);
    if (!server.setProfileOffer({engine.backendName(), 0, 0, 0})) return 3;
    stt::AudioJobQueue queue(1);
    std::atomic<bool> running{true};
    std::mutex logMutex;
    const auto log = [&](const char* stage, const stt::AudioData& request, bool sent = false, int64_t decodeUs = 0) {
        const auto elapsed = std::chrono::duration_cast<std::chrono::microseconds>(Clock::now() - origin).count();
        std::lock_guard lock(logMutex);
        std::cout << "stage=" << stage << " segment=" << request.segment_id << " samples=" << request.samples.size()
                  << " mono_us=" << elapsed << " sent=" << sent << " decode_us=" << decodeUs << std::endl;
    };
    server.setAudioCallback([&](stt::AudioData audio) {
        log("received", audio);
        if (!running) {
            log("stopped", audio, server.rejectAudio(audio, stt::wire::AudioFailure::Stopped));
        } else if (!queue.tryPush(std::move(audio))) {
            log("queue_rejected", audio, server.rejectAudio(audio, stt::wire::AudioFailure::Busy));
        }
    });
    if (!server.start(27000)) return 3;
    std::thread worker([&] {
        stt::AudioData audio;
        while (queue.waitPop(audio)) {
            log("worker_start", audio);
            if (!running || !audio.request_active->load()) {
                log("inactive", audio);
            } else if (audio.sample_rate != 16000 || audio.channels != 1 ||
                       audio.samples.size() < stt::minimumRecognitionSamples) {
                log("invalid", audio, server.rejectAudio(audio, stt::wire::AudioFailure::InvalidAudio));
            } else {
                log("accepted", audio, server.acceptAudio(audio));
                const auto start = Clock::now();
                const auto result = engine.recognize(audio.samples, audio.request_active.get());
                const auto us = std::chrono::duration_cast<std::chrono::microseconds>(Clock::now() - start).count();
                if (!running || !audio.request_active->load()) {
                    log("inactive", audio, false, us);
                } else if (result) {
                    const auto outcome = stt::postprocessRecognizedText(result->text);
                    const bool sent = outcome.text.empty() ? server.finishAudio(audio)
                        : server.sendText(outcome.text, result->emotion, result->event, audio);
                    log(outcome.text.empty() ? "no_text" : "text", audio, sent, us);
                } else {
                    log("decode_failed", audio, server.rejectAudio(audio, stt::wire::AudioFailure::DecodeFailed), us);
                }
            }
            server.finishAudio(audio);
        }
    });
    {
        std::lock_guard lock(logMutex);
        std::cout << "ready pid=" << getpid() << " cap=" << capacity << " backend=" << engine.backendName()
                  << " init_us=" << std::chrono::duration_cast<std::chrono::microseconds>(origin - initStart).count()
                  << std::endl;
    }
    const auto deadline = Clock::now() + 365s;
    while (!stopRequested && Clock::now() < deadline) std::this_thread::sleep_for(100ms);
    running = false;
    queue.cancel();
    server.stop();
    worker.join();
    std::cout << "stopped dropped_jobs=" << queue.droppedJobs() << std::endl;
}
