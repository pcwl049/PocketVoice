#pragma once

#include "protocol.h"

#include <bit>
#include <cstddef>
#include <cstring>
#include <expected>
#include <limits>
#include <span>
#include <string>
#include <string_view>

namespace stt::wire {

// v1 mixes big-endian integer fields with little-endian IEEE-754 PCM.
// Both supported targets use this representation; don't silently change it.
static_assert(std::endian::native == std::endian::little &&
              sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);
inline constexpr size_t headerSize = 8;
inline constexpr uint32_t maxAudioBytes = 16u * 1024 * 1024; // > four minutes at 16 kHz mono
inline constexpr uint32_t maxTextBytes = 1024u * 1024;
inline constexpr uint32_t maxControlBytes = 64u * 1024;

enum class Error { badHeader, badMagic, badType, badSize, badFormat };
template<class T> using Result = std::expected<T, Error>;
using Bytes = std::span<const std::byte>;
inline Bytes asBytes(std::span<const uint8_t> bytes) noexcept { return std::as_bytes(bytes); }
using Packet = std::vector<uint8_t>;

namespace detail {
constexpr uint8_t octet(std::byte b) noexcept { return std::to_integer<uint8_t>(b); }
inline uint32_t read32(Bytes b) {
    return (uint32_t{octet(b[0])} << 24) | (uint32_t{octet(b[1])} << 16) |
           (uint32_t{octet(b[2])} << 8) | octet(b[3]);
}
inline void write32(Packet& b, uint32_t v) {
    for (auto shift : {24, 16, 8, 0}) b.push_back(static_cast<uint8_t>(v >> shift));
}
inline Packet beginPacket(MessageType type, uint8_t flags, uint32_t len) {
    Packet p;
    p.reserve(headerSize + len);
    p.push_back(static_cast<uint8_t>(MAGIC >> 8));
    p.push_back(static_cast<uint8_t>(MAGIC & 0xff));
    p.push_back(static_cast<uint8_t>(type));
    p.push_back(flags);
    write32(p, len);
    return p;
}
inline constexpr uint32_t overhead(uint8_t flags) {
    return 6 + ((flags & FLAG_HAS_SEGMENT_ID) ? 4 : 0);
}
} // namespace detail

enum class ControlKind : uint8_t {
    CapacityRequest = 1, CapacityReply = 2, NoText = 3, ProfileRequest = 4, TerminalDetailsRequest = 6,
    Accepted = 8, PreferredCapacityRequest = 9, PreferredCapacityReply = 10,
    StageRequest = 11, StageReply = 12, StageCommit = 13, StageDiscard = 14
};
struct Control {
    ControlKind kind;
    uint32_t value;
};
inline constexpr uint32_t maxFinalSamples = (maxAudioBytes - detail::overhead(FLAG_HAS_SEGMENT_ID)) / sizeof(float);

[[nodiscard]] inline Packet encodeControl(ControlKind kind, uint32_t value) {
    auto p = detail::beginPacket(MessageType::Config, 0, 8);
    p.insert(p.end(), {'P', 'V', 1, static_cast<uint8_t>(kind)});
    detail::write32(p, value);
    return p;
}

[[nodiscard]] inline Result<Control> decodeControl(MessageHeader h, Bytes payload) {
    if (h.type != static_cast<uint8_t>(MessageType::Config)) return std::unexpected(Error::badType);
    if (h.length != 8 || payload.size() != 8) return std::unexpected(Error::badSize);
    if (h.flags || detail::octet(payload[0]) != 'P' || detail::octet(payload[1]) != 'V' ||
        detail::octet(payload[2]) != 1) return std::unexpected(Error::badFormat);
    const auto kind = static_cast<ControlKind>(detail::octet(payload[3]));
    const auto value = detail::read32(payload.subspan(4));
    switch (kind) {
    case ControlKind::CapacityRequest:
    case ControlKind::ProfileRequest:
    case ControlKind::TerminalDetailsRequest:
    case ControlKind::PreferredCapacityRequest:
    case ControlKind::StageRequest:
        if (value == 0) return Control{kind, value};
        break;
    case ControlKind::CapacityReply:
        if (value <= maxFinalSamples) return Control{kind, value};
        break;
    case ControlKind::PreferredCapacityReply:
        if (value == 0 || (value >= 2 * minimumRecognitionSamples && value <= maxFinalSamples)) {
            return Control{kind, value};
        }
        break;
    case ControlKind::NoText:
    case ControlKind::Accepted:
    case ControlKind::StageCommit:
    case ControlKind::StageDiscard:
        return Control{kind, value};
    case ControlKind::StageReply:
        if (value == 1) return Control{kind, value};
        break;
    }
    return std::unexpected(Error::badFormat);
}

enum class AudioFailure : uint32_t {
    Busy = 1, InvalidAudio = 2, Capacity = 3, DecodeFailed = 4, Stopped = 5, StageUnavailable = 6
};

struct AudioRejection {
    uint32_t segmentId;
    AudioFailure reason;
};

inline constexpr uint8_t audioRejectionKind = 7;
inline constexpr uint32_t audioRejectionSize = 12;

[[nodiscard]] inline Packet encodeAudioRejection(AudioRejection rejection) {
    auto packet = detail::beginPacket(MessageType::Config, 0, audioRejectionSize);
    packet.insert(packet.end(), {'P', 'V', 1, audioRejectionKind});
    detail::write32(packet, rejection.segmentId);
    detail::write32(packet, static_cast<uint32_t>(rejection.reason));
    return packet;
}

[[nodiscard]] inline Result<AudioRejection> decodeAudioRejection(MessageHeader header, Bytes payload) {
    if (header.type != static_cast<uint8_t>(MessageType::Config)) return std::unexpected(Error::badType);
    if (header.length != audioRejectionSize || payload.size() != audioRejectionSize) {
        return std::unexpected(Error::badSize);
    }
    if (header.flags || detail::octet(payload[0]) != 'P' || detail::octet(payload[1]) != 'V' ||
        detail::octet(payload[2]) != 1 || detail::octet(payload[3]) != audioRejectionKind) {
        return std::unexpected(Error::badFormat);
    }
    const auto reason = static_cast<AudioFailure>(detail::read32(payload.subspan(8)));
    switch (reason) {
    case AudioFailure::Busy:
    case AudioFailure::InvalidAudio:
    case AudioFailure::Capacity:
    case AudioFailure::DecodeFailed:
    case AudioFailure::Stopped:
    case AudioFailure::StageUnavailable:
        return AudioRejection{detail::read32(payload.subspan(4)), reason};
    }
    return std::unexpected(Error::badFormat);
}

struct ProfileOffer {
    std::string backend;
    uint32_t modelWidth = 0;
    uint32_t contextTokens = 0;
    uint32_t maxNewTokens = 0;
};

inline constexpr uint32_t profileOfferFields = 16;
inline constexpr uint32_t maxBackendName = 48;
inline constexpr uint8_t profileOfferKind = 5;

[[nodiscard]] inline bool validProfile(const ProfileOffer& offer) {
    if (offer.backend.empty() || offer.backend.size() > maxBackendName) return false;
    for (char ch : offer.backend) {
        if (!(ch >= 'a' && ch <= 'z') && !(ch >= '0' && ch <= '9') && ch != '_') return false;
    }
    if (!offer.modelWidth) return offer.contextTokens == 0 && offer.maxNewTokens == 0;
    return offer.maxNewTokens > 0 && offer.maxNewTokens <= offer.contextTokens;
}

[[nodiscard]] inline Result<Packet> encodeProfileOffer(const ProfileOffer& offer) {
    if (!validProfile(offer)) return std::unexpected(Error::badFormat);
    auto packet = detail::beginPacket(MessageType::Config, 0,
                                      profileOfferFields + static_cast<uint32_t>(offer.backend.size()));
    packet.insert(packet.end(), {'P', 'V', 1, profileOfferKind});
    detail::write32(packet, offer.modelWidth);
    detail::write32(packet, offer.contextTokens);
    detail::write32(packet, offer.maxNewTokens);
    packet.insert(packet.end(), offer.backend.begin(), offer.backend.end());
    return packet;
}

[[nodiscard]] inline Result<ProfileOffer> decodeProfileOffer(MessageHeader header, Bytes payload) {
    if (header.type != static_cast<uint8_t>(MessageType::Config)) return std::unexpected(Error::badType);
    if (header.length != payload.size() || payload.size() <= profileOfferFields ||
        payload.size() > profileOfferFields + maxBackendName) return std::unexpected(Error::badSize);
    if (header.flags || detail::octet(payload[0]) != 'P' || detail::octet(payload[1]) != 'V' ||
        detail::octet(payload[2]) != 1 || detail::octet(payload[3]) != profileOfferKind) {
        return std::unexpected(Error::badFormat);
    }
    const auto backend = payload.subspan(profileOfferFields);
    ProfileOffer offer{std::string(reinterpret_cast<const char*>(backend.data()), backend.size()),
                       detail::read32(payload.subspan(4)), detail::read32(payload.subspan(8)),
                       detail::read32(payload.subspan(12))};
    if (!validProfile(offer)) return std::unexpected(Error::badFormat);
    return offer;
}

[[nodiscard]] inline Result<MessageHeader> decodeHeader(Bytes bytes) {
    if (bytes.size() != headerSize) return std::unexpected(Error::badHeader);
    MessageHeader h{static_cast<uint16_t>((uint16_t{detail::octet(bytes[0])} << 8) | detail::octet(bytes[1])),
                    detail::octet(bytes[2]), detail::octet(bytes[3]), detail::read32(bytes.subspan(4))};
    if (h.magic != MAGIC) return std::unexpected(Error::badMagic);
    const auto fixed = detail::overhead(h.flags);
    switch (static_cast<MessageType>(h.type)) {
    case MessageType::Audio: case MessageType::StagedAudio:
        if (h.length < fixed || h.length > maxAudioBytes || (h.length - fixed) % 4 != 0)
            return std::unexpected(Error::badSize);
        break;
    case MessageType::Text:
        if (h.length < fixed || h.length > maxTextBytes) return std::unexpected(Error::badSize);
        break;
    case MessageType::Heartbeat: case MessageType::Error: case MessageType::Config:
        if (h.length > maxControlBytes) return std::unexpected(Error::badSize);
        break;
    default: return std::unexpected(Error::badType);
    }
    return h;
}

[[nodiscard]] inline Result<Packet> encodeAudio(std::span<const float> samples,
        uint32_t rate, uint16_t channels, uint8_t flags, uint32_t segmentId) {
    const auto fixed = detail::overhead(flags);
    if (!rate || !channels) return std::unexpected(Error::badFormat);
    if (samples.size() > (maxAudioBytes - fixed) / sizeof(float)) return std::unexpected(Error::badSize);
    auto p = detail::beginPacket(MessageType::Audio, flags, fixed + static_cast<uint32_t>(samples.size_bytes()));
    detail::write32(p, rate);
    p.push_back(static_cast<uint8_t>(channels >> 8));
    p.push_back(static_cast<uint8_t>(channels));
    if (!samples.empty()) {
        const auto* first = reinterpret_cast<const uint8_t*>(samples.data());
        p.insert(p.end(), first, first + samples.size_bytes());
    }
    if (flags & FLAG_HAS_SEGMENT_ID) detail::write32(p, segmentId);
    return p;
}

[[nodiscard]] inline Result<AudioMessage> decodeAudio(MessageHeader h, Bytes payload) {
    const auto fixed = detail::overhead(h.flags);
    if (h.type != static_cast<uint8_t>(MessageType::Audio)) return std::unexpected(Error::badType);
    if (payload.size() != h.length || h.length < fixed || h.length > maxAudioBytes ||
        (h.length - fixed) % sizeof(float) != 0) return std::unexpected(Error::badSize);
    AudioMessage msg;
    msg.header = h;
    msg.sample_rate = detail::read32(payload);
    msg.channels = static_cast<uint16_t>((uint16_t{detail::octet(payload[4])} << 8) | detail::octet(payload[5]));
    if (!msg.sample_rate || !msg.channels) return std::unexpected(Error::badFormat);
    if (msg.hasSegmentId()) msg.segment_id = detail::read32(payload.last(4));
    const auto sampleBytes = h.length - fixed;
    msg.samples.resize(sampleBytes / sizeof(float));
    if (sampleBytes) std::memcpy(msg.samples.data(), payload.data() + 6, sampleBytes);
    return msg;
}

[[nodiscard]] inline Result<Packet> encodeStagedAudio(std::span<const float> samples, uint32_t segmentId) {
    auto packet = encodeAudio(samples, 16000, 1, FLAG_FINAL | FLAG_HAS_SEGMENT_ID, segmentId);
    if (packet) (*packet)[2] = static_cast<uint8_t>(MessageType::StagedAudio);
    return packet;
}

[[nodiscard]] inline Result<Packet> encodeText(std::string_view text, Emotion emotion,
        AudioEvent event, uint8_t flags, uint32_t segmentId) {
    const auto fixed = detail::overhead(flags);
    if (text.size() > maxTextBytes - fixed) return std::unexpected(Error::badSize);
    const auto len = static_cast<uint32_t>(text.size());
    auto p = detail::beginPacket(MessageType::Text, flags, fixed + len);
    detail::write32(p, len);
    if (!text.empty()) p.insert(p.end(), text.begin(), text.end());
    // Metadata bytes exist even when the corresponding presence flag is clear.
    p.push_back(static_cast<uint8_t>(emotion));
    p.push_back(static_cast<uint8_t>(event));
    if (flags & FLAG_HAS_SEGMENT_ID) detail::write32(p, segmentId);
    return p;
}

[[nodiscard]] inline Result<TextMessage> decodeText(MessageHeader h, Bytes payload) {
    const auto fixed = detail::overhead(h.flags);
    if (h.type != static_cast<uint8_t>(MessageType::Text)) return std::unexpected(Error::badType);
    if (payload.size() != h.length || h.length < fixed || h.length > maxTextBytes)
        return std::unexpected(Error::badSize);
    const auto len = detail::read32(payload);
    if (len != h.length - fixed) return std::unexpected(Error::badSize);
    TextMessage msg;
    msg.header = h;
    msg.text.assign(reinterpret_cast<const char*>(payload.data() + 4), len);
    msg.emotion = static_cast<Emotion>(detail::octet(payload[4 + len]));
    msg.event = static_cast<AudioEvent>(detail::octet(payload[5 + len]));
    if (msg.hasSegmentId()) msg.segment_id = detail::read32(payload.last(4));
    return msg;
}

} // namespace stt::wire
