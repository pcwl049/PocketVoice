#include "chatbox_queue.h"

#include <cassert>
#include <cstdio>
#include <string>
#include <tuple>
#include <vector>

struct FakeClock {
    int64_t nowMs = 0;
    int64_t operator()() const { return nowMs; }
};

int main() {
    FakeClock clock;
    std::vector<std::string> sent;
    std::vector<uint32_t> sentSegments;

    stt::ChatBoxQueue queue(
        [&sent](const std::string& text) {
            sent.push_back(text);
            return true;
        },
        [&clock]() { return clock(); },
        [&sentSegments](uint32_t segmentId, bool ok) {
            assert(ok);
            sentSegments.push_back(segmentId);
        }
    );
    queue.setIntervalMs(1500);

    queue.enqueue({"first", "second", "second", "third"}, 41);
    auto snapshot = queue.snapshot();
    assert(snapshot.pending_count == 3);
    assert(snapshot.sent_count == 0);
    assert(snapshot.skipped_duplicate_count == 1);

    assert(queue.tick());
    assert(sent.size() == 1);
    assert(sent[0] == "first");
    snapshot = queue.snapshot();
    assert(snapshot.pending_count == 2);
    assert(snapshot.sent_count == 1);
    assert(snapshot.last_sent_text == "first");

    clock.nowMs = 1000;
    assert(!queue.tick());
    assert(sent.size() == 1);

    clock.nowMs = 1500;
    assert(queue.tick());
    assert(sent.size() == 2);
    assert(sent[1] == "second");

    queue.setPaused(true);
    assert(queue.snapshot().paused);
    clock.nowMs = 3000;
    assert(!queue.tick());
    assert(sent.size() == 2);
    assert(queue.snapshot().pending_count == 1);

    queue.setPaused(false);
    assert(!queue.snapshot().paused);
    assert(queue.tick());
    assert(sent.size() == 3);
    assert(sent[2] == "third");

    queue.enqueue({"first", "fourth"}, 42);
    snapshot = queue.snapshot();
    assert(snapshot.pending_count == 1);
    assert(snapshot.skipped_duplicate_count == 2);

    clock.nowMs = 4500;
    assert(queue.tick());
    assert(sent.size() == 4);
    assert(sent[3] == "fourth");
    assert((sentSegments == std::vector<uint32_t>{41, 41, 41, 42}));

    queue.enqueue({"fifth", "sixth"});
    assert(queue.snapshot().pending_count == 2);
    queue.clear();
    snapshot = queue.snapshot();
    assert(snapshot.pending_count == 0);
    assert(snapshot.sending == false);

    std::vector<uint32_t> droppedSegments;
    stt::ChatBoxQueue overloaded(
        [&sent](const std::string& text) {
            sent.push_back(text);
            return true;
        },
        [&clock]() { return clock(); },
        {},
        [&droppedSegments](uint32_t segmentId, const char*) {
            droppedSegments.push_back(segmentId);
        }
    );
    overloaded.setPaused(true);
    for (uint32_t id = 1; id <= 20; id++) {
        overloaded.enqueue({std::to_string(id)}, id);
    }
    assert(overloaded.snapshot().pending_count == 16);
    assert(overloaded.snapshot().failed_count == 4);
    assert((droppedSegments == std::vector<uint32_t>{17, 18, 19, 20}));
    clock.nowMs += 5999;
    assert(!overloaded.tick());
    assert(overloaded.snapshot().pending_count == 16);
    clock.nowMs++;
    assert(!overloaded.tick());
    assert(overloaded.snapshot().pending_count == 0);
    assert(overloaded.snapshot().failed_count == 20);
    assert(droppedSegments.size() == 20 && droppedSegments[4] == 1 && droppedSegments.back() == 16);
    overloaded.setPaused(false);
    overloaded.enqueue({"fresh"}, 21);
    assert(overloaded.tick());
    assert(sent.back() == "fresh");

    size_t attempts = 0;
    stt::ChatBoxQueue retry(
        [&attempts](const std::string&) { return ++attempts > 1; },
        [&clock]() { return clock(); }
    );
    retry.enqueue({"stale"}, 22);
    assert(!retry.tick());
    assert(attempts == 1 && retry.snapshot().pending_count == 1);
    clock.nowMs += 6000;
    assert(!retry.tick());
    assert(attempts == 1 && retry.snapshot().pending_count == 0);
    retry.enqueue({"recovered"}, 23);
    assert(retry.tick());
    assert(attempts == 2 && retry.snapshot().last_sent_text == "recovered");

    FakeClock pacingClock;
    int pacingAttempts = 0;
    int pacingCallbacks = 0;
    bool senderReady = true;
    stt::ChatBoxQueue pacing(
        [&](const std::string&) { return ++pacingAttempts != 2; },
        [&] { return pacingClock(); },
        [&](uint32_t, bool) { ++pacingCallbacks; },
        {},
        [&] { return senderReady; }
    );
    pacing.setAutoClearDelayMs(1500);
    pacing.enqueue({"first", "second"}, 25);
    assert(pacing.tick());
    pacingClock.nowMs = 1500;
    senderReady = false;
    assert(!pacing.tick());
    assert(pacingAttempts == 1 && pacingCallbacks == 1);
    assert(pacing.snapshot().pending_count == 1 && pacing.snapshot().failed_count == 0);
    pacingClock.nowMs = 1501;
    senderReady = true;
    assert(!pacing.tick());
    assert(pacingAttempts == 2 && pacingCallbacks == 2);
    assert(pacing.snapshot().pending_count == 1 && pacing.snapshot().failed_count == 1);
    assert(pacing.tick());
    pacingClock.nowMs = 3001;
    senderReady = false;
    assert(!pacing.tick());
    assert(pacingAttempts == 3 && pacing.snapshot().failed_count == 1);
    senderReady = true;
    assert(pacing.tick());
    assert(pacingAttempts == 4 && pacing.snapshot().last_sent_text.empty());

    overloaded.setPaused(true);
    overloaded.enqueue({"old session"}, 24);
    overloaded.endSession();
    assert(overloaded.snapshot().paused && overloaded.snapshot().pending_count == 0);
    assert(droppedSegments.back() == 24);
    overloaded.enqueue({"fresh"}, 25);
    assert(overloaded.snapshot().pending_count == 1);
    overloaded.setPaused(false);
    clock.nowMs += 1500;
    assert(overloaded.tick());
    assert(sent.back() == "fresh");

    // Model the replay burst with three older fragments ahead of one publication.
    auto runBurst = [](const std::vector<std::string>& publication, std::vector<std::string> expected,
                       size_t expectedExpired, std::string packedPair = {}) {
        FakeClock clock;
        std::vector<std::string> delivered;
        std::vector<uint32_t> expired;
        stt::ChatBoxQueue queue(
            [&](const std::string& text) {
                delivered.push_back(text);
                return true;
            },
            [&]() { return clock(); },
            {},
            [&](uint32_t segmentId, const char*) { expired.push_back(segmentId); }
        );
        queue.setIntervalMs(1500);
        queue.enqueue({"previous"}, 53);
        assert(queue.tick());

        clock.nowMs = 200;
        queue.enqueue({"older tail"}, 53);
        queue.enqueue({"older first", "older second"}, 54);
        clock.nowMs = 559;
        queue.enqueue(publication, 55, packedPair);

        for (int64_t tick : {1500, 3000, 4500, 6000}) {
            clock.nowMs = tick;
            assert(queue.tick());
        }
        clock.nowMs = 6559;
        assert(!queue.tick());
        clock.nowMs = 7500;
        assert(!queue.tick());
        assert(queue.snapshot().pending_count == 0);
        assert(delivered == expected);
        assert(expired == std::vector<uint32_t>(expectedExpired, 55));
        if (!packedPair.empty() && expectedExpired == 0) {
            assert(queue.snapshot().last_sent_text == packedPair);
            queue.enqueue(publication, 56);
            assert(queue.snapshot().pending_count == 0);
            assert(queue.snapshot().skipped_duplicate_count == 2);
        }
    };
    const std::string prefix = "v ";
    const std::string firstBody(70, 'a');
    const std::string secondBody(70, 'b');
    runBurst({prefix + firstBody, prefix + secondBody},
             {"previous", "older tail", "older first", "older second", prefix + firstBody}, 1);
    assert(prefix.size() + firstBody.size() + secondBody.size() <= 144);
    runBurst({prefix + firstBody, prefix + secondBody},
             {"previous", "older tail", "older first", "older second", prefix + firstBody + secondBody},
             0, prefix + firstBody + secondBody);
    runBurst({"older ", "first"}, {"previous", "older tail", "older first", "older second", "older "},
             1, "older first");

    {
        using Identity = stt::ChatBoxQueue::FragmentIdentity;
        FakeClock clock;
        stt::ChatBoxQueue audited([](const std::string&) { return true; }, [&] { return clock(); });
        std::vector<std::tuple<std::string, uint64_t, uint64_t>> events;
        std::vector<Identity> attempts;
        audited.setDeliveryAudit(
            [&](const char* event, Identity fragment, const std::string&) {
                assert(fragment.segment == 71);
                events.emplace_back(event, fragment.id, fragment.paired_id);
            },
            [&](const std::string& payload, Identity fragment) {
                assert(payload == "first second");
                attempts.push_back(fragment);
                return attempts.size() > 1;
            });
        audited.enqueue({"first", "second"}, 71, "first second");
        clock.nowMs = 4500;
        assert(!audited.tick());
        clock.nowMs = 4501;
        assert(audited.tick());
        assert(attempts.size() == 2 && attempts[0].id == 1 && attempts[0].paired_id == 2
               && attempts[1].id == 1 && attempts[1].paired_id == 2);
        const std::vector<std::tuple<std::string, uint64_t, uint64_t>> expected{
            {"planned", 1, 0}, {"admitted", 1, 0}, {"planned", 2, 0}, {"admitted", 2, 0},
            {"eligible", 1, 2}, {"retry_pending", 1, 2}, {"eligible", 1, 2}, {"completed", 1, 2},
        };
        assert(events == expected);

        audited.enqueue({"to-clear"}, 71);
        audited.clear();
        assert(events.back() == std::make_tuple(std::string("cleared"), uint64_t{3}, uint64_t{0}));
    }

    puts("chatbox_queue tests passed");
    return 0;
}
