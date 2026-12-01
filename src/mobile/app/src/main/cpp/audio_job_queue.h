#pragma once

#include "network.h"

#include <condition_variable>
#include <cstddef>
#include <deque>
#include <mutex>

namespace stt {

class AudioJobQueue {
public:
    explicit AudioJobQueue(size_t capacity);

    // A rejected job is not moved from; the producer can still inspect it.
    bool tryPush(AudioData&& audio);
    bool tryPush(const AudioData& audio);
    bool waitPop(AudioData& audio);
    void stop();
    void cancel();
    void clear();

    size_t size() const;
    size_t droppedJobs() const;

private:
    template <class T> bool pushIfSpace(T&& audio);
    const size_t m_capacity;
    mutable std::mutex m_mutex;
    std::condition_variable m_cv;
    std::deque<AudioData> m_queue;
    bool m_stopped = false;
    size_t m_droppedJobs = 0;
};

}
