#include "audio_job_queue.h"

#include <chrono>
#include <utility>

namespace stt {

AudioJobQueue::AudioJobQueue(size_t capacity, Observer observer)
    : m_capacity(capacity), m_observer(std::move(observer)) {}

bool AudioJobQueue::tryPush(AudioData&& audio) {
    return pushIfSpace(std::move(audio));
}

bool AudioJobQueue::tryPush(const AudioData& audio) {
    return pushIfSpace(audio);
}

template <class T>
bool AudioJobQueue::pushIfSpace(T&& audio) {
    std::vector<Observation> batch;
    if (m_observer) batch.reserve(m_capacity + 1);
    std::unique_lock lock(m_mutex);
    for (auto it = m_queue.begin(); it != m_queue.end();) {
        const auto& pending = it->audio;
        if (pending.request_active && !pending.request_active->load()) {
            auto discarded = std::move(*it);
            it = m_queue.erase(it);
            record(batch, Event::Inactive, discarded.id, discarded.audio);
        } else {
            ++it;
        }
    }
    const auto id = m_nextJobId++;
    if (m_stopped || m_queue.size() >= m_capacity) {
        ++m_droppedJobs;
        record(batch, Event::Rejected, id, audio);
        lock.unlock();
        emit(batch);
        return false;
    }

    m_queue.push_back(Job{id, std::forward<T>(audio)});
    record(batch, Event::Enqueued, id, m_queue.back().audio);
    lock.unlock();
    m_cv.notify_one();
    emit(batch);
    return true;
}

bool AudioJobQueue::waitPop(AudioData& audio) {
    std::unique_lock<std::mutex> lock(m_mutex);
    m_cv.wait(lock, [&]() {
        return m_stopped || !m_queue.empty();
    });

    if (m_queue.empty()) {
        return false;
    }

    auto job = std::move(m_queue.front());
    m_queue.pop_front();
    if (m_observer) {
        const auto observation = capture(Event::Dequeued, job.id, job.audio);
        lock.unlock();
        m_observer(observation);
    }
    audio = std::move(job.audio);
    return true;
}

void AudioJobQueue::stop() {
    {
        std::lock_guard lock(m_mutex);
        m_stopped = true;
    }
    m_cv.notify_all();
}

void AudioJobQueue::cancel() {
    discard(Event::Cancelled);
}

void AudioJobQueue::clear() {
    discard(Event::Cleared);
}

void AudioJobQueue::discard(Event event) {
    std::vector<Observation> batch;
    if (m_observer) batch.reserve(m_capacity);
    std::unique_lock lock(m_mutex);
    if (event == Event::Cancelled) m_stopped = true;
    while (!m_queue.empty()) {
        auto job = std::move(m_queue.front());
        m_queue.pop_front();
        record(batch, event, job.id, job.audio);
    }
    lock.unlock();
    if (event == Event::Cancelled) m_cv.notify_all();
    emit(batch);
}

AudioJobQueue::Observation AudioJobQueue::capture(Event event, uint64_t job, const AudioData& audio) {
    const auto now = std::chrono::steady_clock::now().time_since_epoch();
    return {event, m_nextSequence++, job, audio.connection_generation, audio.segment_id, audio.is_final,
            m_queue.size(), std::chrono::duration_cast<std::chrono::nanoseconds>(now).count()};
}

void AudioJobQueue::record(std::vector<Observation>& batch, Event event, uint64_t job, const AudioData& audio) {
    if (m_observer) batch.push_back(capture(event, job, audio));
}

void AudioJobQueue::emit(const std::vector<Observation>& batch) const {
    for (const auto& observation : batch) m_observer(observation);
}

size_t AudioJobQueue::size() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_queue.size();
}

size_t AudioJobQueue::droppedJobs() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_droppedJobs;
}

uint64_t AudioJobQueue::observationCount() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_nextSequence - 1;
}

}
