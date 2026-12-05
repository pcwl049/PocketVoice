#include "audio_job_queue.h"

#include <cassert>
#include <cstdio>
#include <latch>
#include <thread>
#include <vector>

static stt::AudioData makeAudio(int marker) {
    stt::AudioData audio;
    audio.sample_rate = 16000;
    audio.channels = 1;
    audio.is_final = true;
    audio.samples = {static_cast<float>(marker)};
    return audio;
}

int main() {
    {
        stt::AudioJobQueue queue(2);
        assert(queue.tryPush(makeAudio(1)));
        assert(queue.tryPush(makeAudio(2)));
        assert(!queue.tryPush(makeAudio(3)));
        assert(queue.droppedJobs() == 1);
        assert(queue.size() == 2);

        stt::AudioData first;
        stt::AudioData second;
        assert(queue.waitPop(first));
        assert(queue.waitPop(second));
        assert(first.samples[0] == 1.0f);
        assert(second.samples[0] == 2.0f);
    }

    {
        stt::AudioJobQueue queue(1);
        assert(queue.tryPush(makeAudio(4)));
        queue.clear();
        assert(queue.size() == 0);
        assert(queue.tryPush(makeAudio(5)));
        stt::AudioData audio;
        assert(queue.waitPop(audio));
        assert(audio.samples[0] == 5.0f);
    }

    {
        stt::AudioJobQueue queue(1);
        bool woke = false;
        std::thread waiter([&]() {
            stt::AudioData audio;
            woke = !queue.waitPop(audio);
        });
        queue.stop();
        waiter.join();
        assert(woke);
    }

    {
        stt::AudioJobQueue queue(1);
        assert(queue.tryPush(makeAudio(6)));
        queue.cancel();
        assert(queue.size() == 0);
        assert(!queue.tryPush(makeAudio(7)));
        stt::AudioData audio;
        assert(!queue.waitPop(audio));
    }

    {
        stt::AudioJobQueue queue(1);
        auto cancelled = makeAudio(8);
        cancelled.request_active = std::make_shared<std::atomic<bool>>(true);
        assert(queue.tryPush(cancelled));
        cancelled.request_active->store(false);
        assert(queue.tryPush(makeAudio(9)));
        assert(queue.droppedJobs() == 0);
        stt::AudioData audio;
        assert(queue.waitPop(audio));
        assert(audio.samples[0] == 9.0f);
    }

    {
        using Event = stt::AudioJobQueue::Event;
        struct Observation {
            Event event;
            uint64_t id;
            uint64_t connection;
            size_t pending;
            bool operator==(const Observation&) const = default;
        };
        std::vector<Observation> recorded;
        recorded.reserve(12);
        int64_t previousNs = 0;
        stt::AudioJobQueue* observedQueue = nullptr;
        stt::AudioJobQueue queue(1, [&](const stt::AudioJobQueue::Observation& event) noexcept {
            assert(observedQueue->size() <= 1);
            assert(event.sequence == recorded.size() + 1 && event.monotonicNs >= previousNs);
            previousNs = event.monotonicNs;
            recorded.push_back({event.event, event.job, event.connection, event.pending});
        });
        observedQueue = &queue;
        auto first = makeAudio(10);
        first.connection_generation = 4;
        first.request_active = std::make_shared<std::atomic<bool>>(true);
        assert(queue.tryPush(first));
        auto rejected = makeAudio(11);
        assert(!queue.tryPush(std::move(rejected)));
        assert(rejected.samples[0] == 11.0f);

        first.request_active->store(false);
        auto next = makeAudio(12);
        next.connection_generation = 5;
        assert(queue.tryPush(next));
        stt::AudioData audio;
        assert(queue.waitPop(audio));
        assert(audio.samples[0] == 12.0f);
        assert(queue.tryPush(next));
        queue.clear();
        assert(queue.tryPush(next));
        queue.cancel();
        assert(!queue.tryPush(next));
        assert(!queue.waitPop(audio));

        const std::vector<Observation> expected{
            {Event::Enqueued, 1, 4, 1}, {Event::Rejected, 2, 0, 1},
            {Event::Inactive, 1, 4, 0}, {Event::Enqueued, 3, 5, 1},
            {Event::Dequeued, 3, 5, 0}, {Event::Enqueued, 4, 5, 1},
            {Event::Cleared, 4, 5, 0}, {Event::Enqueued, 5, 5, 1},
            {Event::Cancelled, 5, 5, 0}, {Event::Rejected, 6, 5, 0},
        };
        assert(recorded == expected);
        assert(queue.observationCount() == expected.size());
    }

    {
        using Event = stt::AudioJobQueue::Event;
        std::latch admissionCaptured(1);
        std::latch removalLogged(1);
        std::vector<uint64_t> deliveryOrder;
        deliveryOrder.reserve(2);
        stt::AudioJobQueue queue(1, [&](const stt::AudioJobQueue::Observation& event) noexcept {
            if (event.event == Event::Enqueued) {
                admissionCaptured.count_down();
                removalLogged.wait();
                deliveryOrder.push_back(event.sequence);
            } else {
                assert(event.event == Event::Dequeued);
                deliveryOrder.push_back(event.sequence);
                removalLogged.count_down();
            }
        });
        std::thread producer([&] { assert(queue.tryPush(makeAudio(13))); });
        admissionCaptured.wait();
        queue.stop();
        stt::AudioData audio;
        assert(queue.waitPop(audio));
        assert(audio.samples[0] == 13.0f);
        assert(!queue.waitPop(audio));
        producer.join();
        assert((deliveryOrder == std::vector<uint64_t>{2, 1}));
        assert(queue.observationCount() == 2);
    }

    puts("audio_job_queue tests passed");
    return 0;
}
