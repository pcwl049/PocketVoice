#pragma once

#include <string>
#include <unordered_map>
#include <fstream>
#include <cmath>
#include <expected>
#include <limits>
#include <string_view>
#include <type_traits>
#include <nlohmann/json.hpp>

namespace stt {

struct VadConfig {
    std::string backend = "firered";
    std::string model = "models/fireredvad";
    std::string fallback_model = "models/silero_vad.onnx";
    float silence_threshold = 0.45f;
    float speech_threshold = 0.4f;
    float end_silence_duration = 0.9f;
    float min_speech_duration = 0.3f;
    float max_speech_duration = 18.0f;
    bool trim_forced_split_padding = false;
    int sample_rate = 16000;
};

struct MergeConfig {
    float window = 1.5f;
    int max_segments = 5;
    float max_total_duration = 30.0f;
    float inter_segment_silence = 0.15f;
    std::string separator = "，";
};

struct OscListenConfig {
    int port = 9001;
    std::string address = "/avatar/parameters/voice";
};

struct OscSendConfig {
    std::string ip = "127.0.0.1";
    int port = 9000;
    std::string chatbox_address = "/chatbox/input";
    bool send_emotion = true;
};

struct OscConfig {
    OscListenConfig listen;
    OscSendConfig send;
};

struct NetworkConfig {
    std::string mode = "usb";
    std::string host = "127.0.0.1";
    int port = 18080;
    int timeout = 5000;
    int retry_count = 3;
    int heartbeat_interval = 1000;
    bool use_preferred_audio_capacity = false;
    bool stage_audio = false;
};

struct SttConfig {
    std::string model = "sensevoice";
    std::string language = "auto";
    bool use_emotion = true;
    bool use_event = true;
};

struct DisplayConfig {
    bool show_emotion_icon = true;
    std::unordered_map<std::string, std::string> emotion_icons = {
        {"HAPPY", "😊"},
        {"SAD", "😢"},
        {"ANGRY", "😠"},
        {"FEAR", "😨"},
        {"SURPRISE", "😲"},
        {"DISGUST", "🤢"},
        {"NEUTRAL", ""},
        {"UNKNOWN", ""}
    };
    int max_text_length = 144;
    int chatbox_clear_delay_ms = 6000;
    bool pack_expiring_chatbox = false;
};

struct LogConfig {
    std::string level = "info";
    std::string file = "stt.log";
    int max_size = 10485760;
};

struct Config {
    std::string version = "1.0.0";
    VadConfig vad;
    MergeConfig merge;
    OscConfig osc;
    NetworkConfig network;
    SttConfig stt;
    DisplayConfig display;
    LogConfig log;
};

// Absent keys retain their own defaults. Present keys must have the expected
// JSON type and range; errors identify the rejected field.
using ConfigResult = std::expected<Config, std::string>;

inline ConfigResult parseConfig(std::string_view input) {
    using Json = nlohmann::json;
    const auto root = Json::parse(input.begin(), input.end(), nullptr, false);
    if (!root.is_object()) return std::unexpected("expected a JSON object");

    Config cfg;
    std::string error;
    const auto section = [&](const Json* parent, const char* key) -> const Json* {
        if (!parent) return nullptr;
        const auto it = parent->find(key);
        if (it == parent->end()) return nullptr;
        if (!it->is_object()) {
            if (error.empty()) error = std::string(key) + ": expected an object";
            return nullptr;
        }
        return &*it;
    };
    const auto field = [&](const Json* parent, const char* path, const char* key, auto& out,
                           double low = 0., double high = (std::numeric_limits<int>::max)()) {
        if (!parent || !error.empty()) return;
        const auto it = parent->find(key);
        if (it == parent->end()) return;
        using T = std::remove_cvref_t<decltype(out)>;
        if constexpr (std::is_same_v<T, std::string>) {
            if (it->is_string()) { out = it->get<std::string>(); return; }
        } else if constexpr (std::is_same_v<T, bool>) {
            if (it->is_boolean()) { out = it->get<bool>(); return; }
        } else {
            if (std::is_integral_v<T> ? it->is_number_integer() : it->is_number()) {
                const auto n = it->get<double>();
                if (std::isfinite(n) && n >= low && n <= high) {
                    out = static_cast<T>(n);
                    return;
                }
            }
        }
        error = std::string(path) + "." + key + ": invalid type or value";
    };
    const auto vad = section(&root, "vad");
    field(vad, "vad", "backend", cfg.vad.backend);
    field(vad, "vad", "model", cfg.vad.model);
    field(vad, "vad", "fallback_model", cfg.vad.fallback_model);
    field(vad, "vad", "silence_threshold", cfg.vad.silence_threshold, 0, 1);
    field(vad, "vad", "speech_threshold", cfg.vad.speech_threshold, 0, 1);
    field(vad, "vad", "end_silence_duration", cfg.vad.end_silence_duration, 0, 3600);
    field(vad, "vad", "min_speech_duration", cfg.vad.min_speech_duration, 0, 3600);
    field(vad, "vad", "max_speech_duration", cfg.vad.max_speech_duration, 0, 3600);
    field(vad, "vad", "trim_forced_split_padding", cfg.vad.trim_forced_split_padding);
    const auto merge = section(&root, "merge");
    field(merge, "merge", "window", cfg.merge.window, 0, 3600);
    field(merge, "merge", "max_segments", cfg.merge.max_segments, 1);
    field(merge, "merge", "max_total_duration", cfg.merge.max_total_duration, 0, 3600);
    field(merge, "merge", "inter_segment_silence", cfg.merge.inter_segment_silence, 0, 3600);
    field(merge, "merge", "separator", cfg.merge.separator);
    const auto osc = section(&root, "osc");
    const auto listen = section(osc, "listen");
    const auto send = section(osc, "send");
    field(listen, "osc.listen", "port", cfg.osc.listen.port, 1, 65535);
    field(send, "osc.send", "port", cfg.osc.send.port, 1, 65535);
    field(send, "osc.send", "ip", cfg.osc.send.ip);
    field(send, "osc.send", "send_emotion", cfg.osc.send.send_emotion);
    const auto network = section(&root, "network");
    field(network, "network", "mode", cfg.network.mode);
    field(network, "network", "host", cfg.network.host);
    field(network, "network", "port", cfg.network.port, 1, 65535);
    field(network, "network", "use_preferred_audio_capacity", cfg.network.use_preferred_audio_capacity);
    field(network, "network", "stage_audio", cfg.network.stage_audio);
    const auto display = section(&root, "display");
    field(display, "display", "max_text_length", cfg.display.max_text_length, 1);
    field(display, "display", "show_emotion_icon", cfg.display.show_emotion_icon);
    field(display, "display", "chatbox_clear_delay_ms", cfg.display.chatbox_clear_delay_ms);
    field(display, "display", "pack_expiring_chatbox", cfg.display.pack_expiring_chatbox);
    if (!error.empty()) return std::unexpected(std::move(error));
    return cfg;
}

inline ConfigResult tryLoadConfig(const std::string& path) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    if (!file) return std::unexpected("cannot open " + path);
    const auto size = file.tellg();
    if (size < 0 || size > 1024 * 1024) return std::unexpected("invalid config file size");
    file.seekg(0);
    std::string contents(static_cast<size_t>(size), '\0');
    if (!file.read(contents.data(), static_cast<std::streamsize>(size)))
        return std::unexpected("cannot read " + path);
    return parseConfig(contents);
}

inline Config loadConfig(const std::string& path) {
    return tryLoadConfig(path).value_or(Config{});
}

} // namespace stt
