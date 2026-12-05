#pragma once

#include <cstdint>
#include <deque>
#include <functional>
#include <string>
#include <vector>

namespace stt {

struct ChatBoxQueueSnapshot {
    size_t pending_count = 0;
    size_t sent_count = 0;
    size_t failed_count = 0;
    size_t skipped_duplicate_count = 0;
    bool sending = false;
    bool paused = false;
    std::string last_sent_text;
    std::string last_error;
};

class ChatBoxQueue {
public:
    struct FragmentIdentity {
        uint64_t id;
        uint32_t segment;
        uint64_t paired_id = 0;
    };

    using SendFn = std::function<bool(const std::string&)>;
    using ClockFn = std::function<int64_t()>;
    using ObserveSendFn = std::function<void(uint32_t, bool)>;
    using ObserveDropFn = std::function<void(uint32_t, const char*)>;
    using CanSendFn = std::function<bool()>;
    using ObserveFragmentFn = std::function<void(const char*, FragmentIdentity, const std::string&)>;
    using SendTrackedFn = std::function<bool(const std::string&, FragmentIdentity)>;

    ChatBoxQueue(SendFn sendFn, ClockFn clockFn, ObserveSendFn observeSend = {},
                 ObserveDropFn observeDrop = {}, CanSendFn canSend = {});

    void setIntervalMs(int64_t intervalMs);
    void setAutoClearDelayMs(int64_t delayMs);
    void setPaused(bool paused);
    void setDeliveryAudit(ObserveFragmentFn observer, SendTrackedFn sendTracked);
    void enqueue(const std::vector<std::string>& texts, uint32_t segmentId = 0, std::string packedPair = {});
    bool tick();
    void clear();
    void endSession();
    ChatBoxQueueSnapshot snapshot() const;

private:
    struct PendingMessage {
        std::string text;
        uint32_t segmentId;
        uint64_t fragmentId;
        int64_t expiresMs;
        std::string packedPair;
    };

    void discardExpired(int64_t nowMs);
    void recordDrop(uint32_t segmentId, const char* reason);
    bool hasSeen(const std::string& text) const;
    void remember(const std::string& text);

    SendFn m_sendFn;
    ClockFn m_clockFn;
    ObserveSendFn m_observeSend;
    ObserveDropFn m_observeDrop;
    CanSendFn m_canSend;
    ObserveFragmentFn m_observeFragment;
    SendTrackedFn m_sendTracked;
    uint64_t m_nextFragmentId = 0;
    int64_t m_intervalMs = 1500;
    int64_t m_autoClearDelayMs = 0;
    int64_t m_lastSendMs = -1500;
    int64_t m_clearDueMs = -1;
    std::deque<PendingMessage> m_pending;
    std::deque<std::string> m_recent;
    ChatBoxQueueSnapshot m_snapshot;
};

}
