#include "chatbox_queue.h"

#include <algorithm>

namespace stt {

namespace {
constexpr int64_t kPendingLifetimeMs = 6000;
constexpr size_t kMaxPendingMessages = 16;
}

ChatBoxQueue::ChatBoxQueue(SendFn sendFn, ClockFn clockFn, ObserveSendFn observeSend,
                           ObserveDropFn observeDrop, CanSendFn canSend)
    : m_sendFn(std::move(sendFn)), m_clockFn(std::move(clockFn)),
      m_observeSend(std::move(observeSend)), m_observeDrop(std::move(observeDrop)),
      m_canSend(std::move(canSend)) {}

void ChatBoxQueue::setIntervalMs(int64_t intervalMs) {
    if (intervalMs > 0) {
        m_intervalMs = intervalMs;
        if (m_lastSendMs < -m_intervalMs) {
            m_lastSendMs = -m_intervalMs;
        }
    }
}

void ChatBoxQueue::setAutoClearDelayMs(int64_t delayMs) {
    m_autoClearDelayMs = delayMs > 0 ? delayMs : 0;
    if (m_autoClearDelayMs == 0) {
        m_clearDueMs = -1;
    }
}

void ChatBoxQueue::setPaused(bool paused) {
    m_snapshot.paused = paused;
    m_snapshot.sending = !paused && !m_pending.empty();
}

void ChatBoxQueue::setDeliveryAudit(ObserveFragmentFn observer, SendTrackedFn sendTracked) {
    m_observeFragment = std::move(observer);
    m_sendTracked = std::move(sendTracked);
}

void ChatBoxQueue::enqueue(const std::vector<std::string>& texts, uint32_t segmentId, std::string packedPair) {
    const int64_t nowMs = m_clockFn ? m_clockFn() : 0;
    discardExpired(nowMs);
    const auto previousSize = m_pending.size();
    for (const auto& text : texts) {
        if (text.empty()) continue;
        const FragmentIdentity identity{m_observeFragment ? ++m_nextFragmentId : 0, segmentId};
        if (m_observeFragment) m_observeFragment("planned", identity, text);
        if (hasSeen(text) || std::ranges::any_of(m_pending, [&](const auto& item) { return item.text == text; })) {
            if (m_observeFragment) m_observeFragment("duplicate", identity, text);
            m_snapshot.skipped_duplicate_count++;
            continue;
        }
        if (m_pending.size() >= kMaxPendingMessages) {
            if (m_observeFragment) m_observeFragment("queue_full", identity, text);
            recordDrop(segmentId, "ChatBox queue is full");
            continue;
        }
        m_pending.push_back({text, segmentId, identity.id, nowMs + kPendingLifetimeMs, {}});
        if (m_observeFragment) m_observeFragment("admitted", identity, text);
    }
    // Only pair candidates admitted consecutively by this call. Their expiration is shared.
    if (!packedPair.empty() && texts.size() == 2 && m_pending.size() == previousSize + 2) {
        m_pending[previousSize].packedPair = std::move(packedPair);
    }
    m_snapshot.pending_count = m_pending.size();
    m_snapshot.sending = !m_snapshot.paused && !m_pending.empty();
}

bool ChatBoxQueue::tick() {
    const int64_t nowMs = m_clockFn ? m_clockFn() : 0;
    discardExpired(nowMs);
    if (m_snapshot.paused) {
        m_snapshot.pending_count = m_pending.size();
        m_snapshot.sending = false;
        return false;
    }

    if (!m_sendFn || !m_clockFn) {
        m_snapshot.pending_count = m_pending.size();
        m_snapshot.sending = false;
        return false;
    }

    if (m_pending.empty()) {
        if (m_clearDueMs >= 0 && nowMs >= m_clearDueMs && (!m_canSend || m_canSend())) {
            if (!m_sendFn("")) {
                m_snapshot.failed_count++;
                m_snapshot.last_error = "send failed";
                m_snapshot.pending_count = 0;
                m_snapshot.sending = false;
                return false;
            }
            m_lastSendMs = nowMs;
            m_clearDueMs = -1;
            m_snapshot.sent_count++;
            m_snapshot.last_sent_text.clear();
            m_snapshot.last_error.clear();
            m_snapshot.pending_count = 0;
            m_snapshot.sending = false;
            return true;
        }
        m_snapshot.pending_count = 0;
        m_snapshot.sending = false;
        return false;
    }

    if (nowMs - m_lastSendMs < m_intervalMs || (m_canSend && !m_canSend())) {
        m_snapshot.pending_count = m_pending.size();
        m_snapshot.sending = !m_snapshot.paused && !m_pending.empty();
        return false;
    }

    const auto& pending = m_pending.front();
    const bool pack = !pending.packedPair.empty() && m_pending.size() >= 2
        && nowMs + m_intervalMs >= m_pending[1].expiresMs && !hasSeen(pending.packedPair)
        && std::ranges::none_of(m_pending, [&](const auto& item) { return item.text == pending.packedPair; });
    const auto& text = pack ? pending.packedPair : pending.text;
    const FragmentIdentity identity{pending.fragmentId, pending.segmentId, pack ? m_pending[1].fragmentId : 0};
    if (m_observeFragment) m_observeFragment("eligible", identity, text);
    const bool sent = m_sendTracked ? m_sendTracked(text, identity) : m_sendFn(text);
    if (m_observeFragment) m_observeFragment(sent ? "completed" : "retry_pending", identity, text);
    if (m_observeSend) m_observeSend(pending.segmentId, sent);
    if (!sent) {
        m_snapshot.failed_count++;
        m_snapshot.last_error = "send failed";
        m_snapshot.pending_count = m_pending.size();
        m_snapshot.sending = !m_snapshot.paused && !m_pending.empty();
        return false;
    }

    remember(pending.text);
    if (pack) remember(m_pending[1].text);
    m_lastSendMs = nowMs;
    m_clearDueMs = m_autoClearDelayMs > 0 ? nowMs + m_autoClearDelayMs : -1;
    m_snapshot.sent_count++;
    m_snapshot.last_sent_text = text;
    m_pending.pop_front();
    if (pack) m_pending.pop_front();
    m_snapshot.last_error.clear();
    m_snapshot.pending_count = m_pending.size();
    m_snapshot.sending = !m_snapshot.paused && !m_pending.empty();
    return true;
}

void ChatBoxQueue::discardExpired(int64_t nowMs) {
    while (!m_pending.empty() && m_pending.front().expiresMs <= nowMs) {
        const auto& item = m_pending.front();
        if (m_observeFragment) m_observeFragment("expired", {item.fragmentId, item.segmentId}, item.text);
        recordDrop(item.segmentId, "ChatBox text expired before sending");
        m_pending.pop_front();
    }
}

void ChatBoxQueue::recordDrop(uint32_t segmentId, const char* reason) {
    m_snapshot.failed_count++;
    m_snapshot.last_error = reason;
    if (m_observeDrop) m_observeDrop(segmentId, reason);
}

void ChatBoxQueue::clear() {
    if (m_observeFragment) {
        for (const auto& item : m_pending)
            m_observeFragment("cleared", {item.fragmentId, item.segmentId}, item.text);
    }
    m_pending.clear();
    m_clearDueMs = -1;
    m_snapshot.pending_count = 0;
    m_snapshot.sending = false;
    m_snapshot.last_error.clear();
}

void ChatBoxQueue::endSession() {
    for (const auto& pending : m_pending) {
        if (m_observeFragment) m_observeFragment("session_ended", {pending.fragmentId, pending.segmentId}, pending.text);
        recordDrop(pending.segmentId, "Phone session ended before sending");
    }
    m_pending.clear();
    m_recent.clear();
    m_clearDueMs = -1;
    m_snapshot.pending_count = 0;
    m_snapshot.sending = false;
}

ChatBoxQueueSnapshot ChatBoxQueue::snapshot() const {
    ChatBoxQueueSnapshot snapshot = m_snapshot;
    snapshot.pending_count = m_pending.size();
    snapshot.sending = !snapshot.paused && !m_pending.empty();
    return snapshot;
}

bool ChatBoxQueue::hasSeen(const std::string& text) const {
    return std::find(m_recent.begin(), m_recent.end(), text) != m_recent.end();
}

void ChatBoxQueue::remember(const std::string& text) {
    m_recent.push_back(text);
    while (m_recent.size() > 10) {
        m_recent.pop_front();
    }
}

}
