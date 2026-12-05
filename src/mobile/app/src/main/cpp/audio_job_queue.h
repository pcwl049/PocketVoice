#pragma once

#include "network.h"

#include <condition_variable>
#include <cstddef>
#include <deque>
#include <functional>
#include <mutex>

namespace stt {

class AudioJobQueue {
public:
    enum class Event { Enqueued, Dequeued, Inactive, Cleared, Cancelled, Rejected };
    struct Observation {
        Event event;
        uint64_t sequence;
        uint64_t job;
        uint64_t connection;
        uint32_t segment;
        bool final;
        size_t pending;
        int64_t monotonicNs;
    };
    // Called outside the queue lock. Observers must be thread-safe and must not throw.
    using Observer = std::function<void(const Observation&)>;
    explicit AudioJobQueue(size_t capacity, Observer observer = {});

    // A rejected job is not moved from; the producer can still inspect it.
    bool tryPush(AudioData&& audio);
    bool tryPush(const AudioData& audio);
    bool waitPop(AudioData& audio);
    void stop();
    void cancel();
    void clear();

    size_t size() const;
    size_t droppedJobs() const;
    uint64_t observationCount() const;

private:
    struct Job {
        uint64_t id;
        AudioData audio;
    };

    template <class T> bool pushIfSpace(T&& audio);
    Observation capture(Event event, uint64_t job, const AudioData& audio);
    void record(std::vector<Observation>& batch, Event event, uint64_t job, const AudioData& audio);
    void emit(const std::vector<Observation>& batch) const;
    void discard(Event event);
    const size_t m_capacity;
    const Observer m_observer;
    mutable std::mutex m_mutex;
    std::condition_variable m_cv;
    std::deque<Job> m_queue;
    uint64_t m_nextJobId = 1;
    uint64_t m_nextSequence = 1;
    bool m_stopped = false;
    size_t m_droppedJobs = 0;
};

}
