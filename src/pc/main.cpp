#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <cstdio>
#include <string>
#include <string_view>
#include <atomic>
#include <thread>
#include <mutex>
#include <vector>
#include <fstream>
#include <condition_variable>
#include <algorithm>
#include <deque>
#include <cctype>
#include <cstdlib>

#include "../common/config.h"
#include "../common/protocol.h"
#include "audio/vad.h"
#include "audio/buffer.h"
#include "audio/pre_roll_buffer.h"
#include "audio/capture_timing_audit.h"
#include "audio/wasapi_capture.h"
#include "osc/sender.h"
#include "network/client.h"
#include "chatbox_formatter.h"
#include "chatbox_queue.h"
#include "pc_app_controller.h"
#include "pc_runtime.h"
#include "pc_logger.h"
#include "status_http_server.h"
#include "embedded_vad_model.h"
#include "pc_webview_window.h"
#include "adb_bridge.h"

#pragma comment(lib, "ws2_32.lib")

using stt::PcLogLevel;

static std::atomic<bool> g_running(true);
static std::atomic<bool> g_finishingLiveSession(false);
static std::mutex g_mutex;

static constexpr int kSampleRate = 16000;
static constexpr size_t kVadPreRollSamples = kSampleRate * 350 / 1000;
static constexpr size_t kVadPostRollSamples = kSampleRate * 350 / 1000;
static constexpr float kLiveRingBufferSeconds =
    12.0f + static_cast<float>(kVadPreRollSamples + kVadPostRollSamples) / kSampleRate;

static stt::Config g_config;
static stt::Vad g_vad;
static stt::AudioBuffer g_buffer;
static std::mutex g_liveCaptureMutex;
static std::atomic<uint64_t> g_captureGeneration{0};
static stt::PreRollBuffer g_preRollBuffer(kSampleRate);
static stt::CaptureTimingAudit g_captureTiming;
static stt::WasapiCapture g_wasapiCapture;
static stt::OscSender g_oscSender;
static stt::NetworkClient g_networkClient;
static stt::ChatBoxFormatter g_chatboxFormatter;
static stt::PcRuntime g_runtime;
static stt::PcAppController g_controller(g_runtime);
static stt::StatusHttpServer g_statusServer(g_runtime);
static stt::PcWebViewWindow g_webViewWindow;

static std::wstring g_currentText;
static std::string g_currentEmotion;
static std::string g_lastText;
static bool g_receivedText = false;
static std::condition_variable g_textCv;
static int g_sentAudioCount = 0;
static std::atomic<uint32_t> g_nextSegmentId{1};
static const std::vector<float>* g_vadSourceSamples = nullptr;
static bool g_applyVadPadding = false;
static bool g_chatboxDryRun = false;
static bool g_oscReady = false;
static bool g_typingActive = false;
static std::mutex g_typingMutex;
static std::thread g_chatboxThread;
static std::atomic<bool> g_chatboxThreadRunning(false);
static stt::ChatBoxQueue* g_chatboxQueue = nullptr;
static bool g_chatboxSessionClosed = false; // Protected by g_chatboxQueueMutex.
static std::mutex g_chatboxQueueMutex;
static std::mutex g_audioInputMutex;
static std::string g_selectedAudioDeviceId;
static std::atomic<bool> g_restartWasapiCapture(false);
static bool g_audioLoopbackMode = false;

struct PendingLiveSegment {
    stt::SpeechSegment segment;
    std::vector<float> preRoll;
    size_t paddedEnd = 0;
    std::chrono::steady_clock::time_point postRollDeadline;
};

static std::deque<PendingLiveSegment> g_pendingLiveSegments;

void onSpeechSegment(const stt::SpeechSegment& segment);
void onTextReceived(const stt::TextResult& result);
void flushPendingLiveSegments(bool force, bool recordedInput = false);
void addPaddedSegmentToBuffer(const stt::SpeechSegment& segment, const float* samples, size_t numSamples,
                              size_t sourceStart);
void setColor(int color);
static void setTyping(bool typing);
static void sendChatBoxTextLocked(const std::string& text, const std::string& emotion, uint32_t segmentId);
static int64_t nowMillis();
static void startChatBoxQueue();
static void stopChatBoxQueue();
static void chatBoxQueueLoop();
static void prepareWavModeOutputs();
static void drainChatBoxQueue(const char* context);
static void configureAudioBuffer();
static void sendBufferedAudio(bool force = false);
static void finishLiveInputWindowLocked();
static void processLiveSamples(const float* samples, size_t sampleCount,
                               const stt::WasapiCapture::PacketTiming* timing = nullptr, uint64_t stream = 0);
static void printRuntimeSnapshot(const char* label);
static void startStatusServer();
static void stopStatusServer();
static void startPcWebView(bool enabled);
static void stopPcWebView();
static std::string handleControlRequest(const std::string& path, const std::string& body);
static std::string controlJson(bool ok, const std::string& action, const std::string& message);
static bool reconnectPhone();
static bool prepareAdbForward();
static std::string resolveVadModelPath();
static void refreshAudioInputSnapshot(const std::string& mode);
static std::string selectedAudioDeviceName(const std::vector<stt::WasapiCapture::AudioInputDevice>& devices,
                                           const std::string& selectedId);
static bool setSelectedAudioDevice(const std::string& deviceId, bool requestRestart);
static std::string extractControlValue(const std::string& path, const std::string& body, const std::string& key);
static std::string urlDecode(const std::string& value);
static int listAudioDevicesAndExit();
static void enableDpiAwareness();

static void clearVadPaddingSource() {
    std::lock_guard<std::mutex> lock(g_mutex);
    g_vadSourceSamples = nullptr;
    g_pendingLiveSegments.clear();
}

static int64_t nowMillis() {
    auto now = std::chrono::steady_clock::now().time_since_epoch();
    return std::chrono::duration_cast<std::chrono::milliseconds>(now).count();
}

static void traceSegment(const char* event, uint32_t segmentId) {
    if (segmentId != 0) {
        if (g_captureTiming.enabled()) g_captureTiming.stage(event, segmentId);
        stt::pcLogf(PcLogLevel::Info, "Timeline", "event=%s segment=%u mono_ms=%lld",
                   event, segmentId, static_cast<long long>(nowMillis()));
    }
}

static bool sendChatBoxPart(const std::string& text, const stt::OscSender::DatagramObserver& observer = {}) {
    if (!g_oscReady) return false;
    const bool sent = g_oscSender.sendChatBoxObserved(text, true, observer);
    if (sent) {
        setColor(10);
        stt::pcLog(PcLogLevel::Info, "ChatBox", "Sent message");
        setColor(7);
    }
    return sent;
}

static void startChatBoxQueue() {
    if (g_chatboxQueue) return;
    g_chatboxFormatter.loadWordList("models/chat_filter_words.txt");
    g_chatboxQueue = new stt::ChatBoxQueue(
        [](const std::string& text) { return sendChatBoxPart(text); },
        nowMillis,
        [](uint32_t segmentId, bool sent) {
            traceSegment(sent ? "osc_sent" : "osc_send_failed", segmentId);
        },
        [](uint32_t segmentId, const char* reason) {
            traceSegment("osc_dropped", segmentId);
            stt::pcLogf(PcLogLevel::Warning, "ChatBox", "%s (segment %u)", reason, segmentId);
        },
        [] { return g_oscSender.canSendChatBox(); }
    );
    if (g_captureTiming.enabled()) {
        using Identity = stt::ChatBoxQueue::FragmentIdentity;
        g_chatboxQueue->setDeliveryAudit(
            [](const char* event, Identity identity, const std::string& text) {
                if (g_captureTiming.contentHashes() &&
                    (std::string_view(event) == "planned" || std::string_view(event) == "eligible")) {
                    const auto packet = stt::OscSender::encodeChatBox(text, true);
                    g_captureTiming.fragment(event, identity.id, identity.segment, identity.paired_id, packet);
                } else {
                    g_captureTiming.fragment(event, identity.id, identity.segment, identity.paired_id);
                }
            },
            [](const std::string& text, Identity identity) {
                return sendChatBoxPart(text, [identity](const auto& packet, bool sent) {
                    g_captureTiming.datagram(identity.id, identity.segment, identity.paired_id, packet, sent);
                });
            });
    }
    g_chatboxQueue->setIntervalMs(1500);
    g_chatboxQueue->setAutoClearDelayMs(g_config.display.chatbox_clear_delay_ms);
    g_runtime.setChatBoxSnapshot(g_chatboxQueue->snapshot());
    g_chatboxThreadRunning = true;
    g_chatboxThread = std::thread(chatBoxQueueLoop);
}

static void stopChatBoxQueue() {
    g_chatboxThreadRunning = false;
    if (g_chatboxThread.joinable()) {
        g_chatboxThread.join();
    }
    {
        std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
        if (g_chatboxQueue) {
            g_runtime.setChatBoxSnapshot(g_chatboxQueue->snapshot());
            delete g_chatboxQueue;
            g_chatboxQueue = nullptr;
        }
    }
}

static void chatBoxQueueLoop() {
    while (g_chatboxThreadRunning) {
        {
            std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
            if (g_chatboxQueue) {
                g_chatboxQueue->tick();
                g_runtime.setChatBoxSnapshot(g_chatboxQueue->snapshot());
            }
        }
        Sleep(50);
    }
}

static void closePhonePublication() {
    std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
    g_chatboxSessionClosed = true;
    g_chatboxFormatter.resetDuplicates();
    if (g_chatboxQueue) {
        g_chatboxQueue->endSession();
        g_runtime.setChatBoxSnapshot(g_chatboxQueue->snapshot());
    }
}

static void onPhoneError(const std::string& error) {
    if (!g_finishingLiveSession) closePhonePublication();
    g_runtime.setPhoneConnected(false);
    g_runtime.setLastError(error);
}

static void prepareWavModeOutputs() {
    g_chatboxFormatter.setMaxChars((size_t)g_config.display.max_text_length);
    if (!g_chatboxDryRun) {
        if (!g_oscSender.init(g_config.osc.send.ip, g_config.osc.send.port)) {
            stt::pcLog(PcLogLevel::Warning, "OSC", "OSC sender initialization failed");
            g_oscReady = false;
        } else {
            g_oscReady = true;
        }
    }
    g_runtime.setOscReady(g_oscReady);
    startChatBoxQueue();
}

static void drainChatBoxQueue(const char* context) {
    if (g_chatboxDryRun) return;

    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(6);
    while (std::chrono::steady_clock::now() < deadline) {
        stt::ChatBoxQueueSnapshot snapshot;
        {
            std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
            if (!g_chatboxQueue) return;
            snapshot = g_chatboxQueue->snapshot();
        }
        if (snapshot.pending_count == 0 && !snapshot.sending) {
            return;
        }
        if (snapshot.paused) break;
        Sleep(50);
    }

    std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
    if (g_chatboxQueue) {
        auto snapshot = g_chatboxQueue->snapshot();
        if (snapshot.pending_count > 0) {
            stt::pcLogf(PcLogLevel::Warning,
                        "ChatBox",
                        "%s exited with %zu queued message(s) still pending",
                        context, snapshot.pending_count);
        }
    }
}

static void configureAudioBuffer() {
    g_buffer.setMergeWindow(g_config.merge.window);
    g_buffer.setMaxSegments(g_config.merge.max_segments);
    g_buffer.setMaxDuration(g_config.merge.max_total_duration);
    g_buffer.setInterSegmentSilence(g_config.merge.inter_segment_silence);
}

static void printRuntimeSnapshot(const char* label) {
    auto snapshot = g_runtime.snapshot();
    stt::pcLogf(PcLogLevel::Info,
                "Runtime",
                "%s running=%s phone=%s osc=%s typing=%s dry_run=%s sent_audio=%d queue_pending=%zu queue_sent=%zu",
                label,
                snapshot.running ? "true" : "false",
                snapshot.phone_connected ? "true" : "false",
                snapshot.osc_ready ? "true" : "false",
                snapshot.typing_active ? "true" : "false",
                snapshot.chatbox_dry_run ? "true" : "false",
                snapshot.sent_audio_count,
                snapshot.chatbox.pending_count,
                snapshot.chatbox.sent_count);
}

static void startStatusServer() {
    g_controller.setReconnectFn(reconnectPhone);
    g_statusServer.setControlHandler(handleControlRequest);
    if (!g_statusServer.start("127.0.0.1", 8766)) {
        g_runtime.setLastError("Status HTTP server failed to start");
    }
}

static void stopStatusServer() {
    g_statusServer.stop();
}

static void enableDpiAwareness() {
    HMODULE user32 = LoadLibraryW(L"user32.dll");
    if (!user32) return;

    using SetProcessDpiAwarenessContextFn = BOOL (WINAPI*)(DPI_AWARENESS_CONTEXT);
    auto setContext = reinterpret_cast<SetProcessDpiAwarenessContextFn>(
        GetProcAddress(user32, "SetProcessDpiAwarenessContext"));
    if (setContext && setContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)) {
        FreeLibrary(user32);
        return;
    }

    using SetProcessDPIAwareFn = BOOL (WINAPI*)();
    auto setAware = reinterpret_cast<SetProcessDPIAwareFn>(
        GetProcAddress(user32, "SetProcessDPIAware"));
    if (setAware) {
        setAware();
    }
    FreeLibrary(user32);
}

static void startPcWebView(bool enabled) {
    if (!enabled) return;

    const std::wstring url = L"http://127.0.0.1:8766/";
    g_webViewWindow.setCloseCallback([] {
        stt::pcLog(PcLogLevel::Info, "UI", "Window close requested");
        g_running = false;
    });
    if (!g_webViewWindow.startDetached(url)) {
        stt::pcLog(PcLogLevel::Error, "UI", "Failed to start WebView2 window");
        g_runtime.setLastError("Failed to start WebView2 window");
    }
}

static void stopPcWebView() {
    g_webViewWindow.stop();
}

static std::string controlJson(bool ok, const std::string& action, const std::string& message) {
    return stt::toControlJson({ok, action, message});
}

static std::string urlDecode(const std::string& value) {
    std::string out;
    out.reserve(value.size());
    for (size_t i = 0; i < value.size(); ++i) {
        if (value[i] == '+' ) {
            out.push_back(' ');
        } else if (value[i] == '%' && i + 2 < value.size() &&
                   std::isxdigit((unsigned char)value[i + 1]) &&
                   std::isxdigit((unsigned char)value[i + 2])) {
            char hex[3] = { value[i + 1], value[i + 2], 0 };
            out.push_back((char)std::strtol(hex, nullptr, 16));
            i += 2;
        } else {
            out.push_back(value[i]);
        }
    }
    return out;
}

static std::string extractControlValue(const std::string& path, const std::string& body, const std::string& key) {
    const std::string queryNeedle = key + "=";
    size_t queryStart = path.find('?');
    if (queryStart != std::string::npos) {
        std::string query = path.substr(queryStart + 1);
        size_t pos = query.find(queryNeedle);
        if (pos != std::string::npos) {
            pos += queryNeedle.size();
            size_t end = query.find('&', pos);
            return urlDecode(query.substr(pos, end == std::string::npos ? std::string::npos : end - pos));
        }
    }

    const std::string jsonNeedle = "\"" + key + "\"";
    size_t keyPos = body.find(jsonNeedle);
    if (keyPos == std::string::npos) return "";
    size_t colon = body.find(':', keyPos + jsonNeedle.size());
    if (colon == std::string::npos) return "";
    size_t quoteStart = body.find('"', colon + 1);
    if (quoteStart == std::string::npos) return "";
    size_t quoteEnd = body.find('"', quoteStart + 1);
    if (quoteEnd == std::string::npos) return "";
    return body.substr(quoteStart + 1, quoteEnd - quoteStart - 1);
}

static std::string selectedAudioDeviceName(const std::vector<stt::WasapiCapture::AudioInputDevice>& devices,
                                           const std::string& selectedId) {
    for (const auto& device : devices) {
        if (!selectedId.empty() && device.id == selectedId) return device.name;
    }
    for (const auto& device : devices) {
        if (device.is_default) return device.name;
    }
    return selectedId.empty() ? "Default recording device" : selectedId;
}

static void refreshAudioInputSnapshot(const std::string& mode) {
    auto devices = stt::WasapiCapture::listInputDevices();
    std::string selectedId;
    {
        std::lock_guard<std::mutex> lock(g_audioInputMutex);
        selectedId = g_selectedAudioDeviceId;
    }

    stt::PcAudioInputSnapshot snapshot;
    snapshot.mode = mode;
    snapshot.selected_device_id = selectedId;
    snapshot.selected_device_name = mode == "loopback" ? "Default playback loopback" : selectedAudioDeviceName(devices, selectedId);
    snapshot.devices.reserve(devices.size());
    for (const auto& device : devices) {
        snapshot.devices.push_back({device.id, device.name, device.is_default});
    }
    g_runtime.setAudioInputSnapshot(std::move(snapshot));
}

static bool setSelectedAudioDevice(const std::string& deviceId, bool requestRestart) {
    if (g_audioLoopbackMode) {
        g_runtime.setLastError("Audio device selection is unavailable in loopback mode");
        stt::pcLog(PcLogLevel::Warning, "Audio", "Audio device selection is unavailable in loopback mode");
        return false;
    }

    auto devices = stt::WasapiCapture::listInputDevices();
    bool found = deviceId.empty();
    for (const auto& device : devices) {
        if (device.id == deviceId) {
            found = true;
            break;
        }
    }
    if (!found) {
        g_runtime.setLastError("Audio input device not found");
        stt::pcLog(PcLogLevel::Error, "Audio", "Audio input device not found");
        return false;
    }

    {
        std::lock_guard<std::mutex> lock(g_audioInputMutex);
        g_selectedAudioDeviceId = deviceId;
    }
    refreshAudioInputSnapshot("capture");
    stt::pcLog(PcLogLevel::Info, "Audio", deviceId.empty() ? "Selected default audio input" : "Selected audio input device");
    if (requestRestart) {
        g_restartWasapiCapture = true;
    }
    return true;
}

static int listAudioDevicesAndExit() {
    auto devices = stt::WasapiCapture::listInputDevices();
    printf("[Audio] Active Windows recording devices:\n");
    if (devices.empty()) {
        printf("  (none)\n");
        return 1;
    }
    for (const auto& device : devices) {
        printf("  %s%s\n", device.is_default ? "* " : "  ", device.name.c_str());
        printf("    id: %s\n", device.id.c_str());
    }
    return 0;
}

static std::string handleControlRequest(const std::string& path, const std::string& body) {
    const std::string basePath = path.substr(0, path.find('?'));
    if (basePath == "/control/listen/start") {
        std::lock_guard<std::mutex> lock(g_liveCaptureMutex);
        if (!g_running) return controlJson(false, "listen.start", "application stopping");
        const bool wasListening = g_runtime.snapshot().listening_active;
        auto result = g_controller.startListening();
        if (!wasListening) ++g_captureGeneration;
        stt::pcLog(PcLogLevel::Info, "Control", "Listening started");
        return stt::toControlJson(result);
    }

    if (basePath == "/control/listen/stop") {
        std::lock_guard<std::mutex> lock(g_liveCaptureMutex);
        const bool wasListening = g_runtime.snapshot().listening_active;
        auto result = g_controller.stopListening();
        if (wasListening) finishLiveInputWindowLocked();
        setTyping(false);
        stt::pcLog(PcLogLevel::Info, "Control", "Listening stopped");
        return stt::toControlJson(result);
    }

    if (basePath == "/control/phone/reconnect") {
        return stt::toControlJson(g_controller.reconnectPhone());
    }

    if (basePath == "/control/audio/input-device") {
        std::string deviceId = extractControlValue(path, body, "id");
        bool ok = setSelectedAudioDevice(deviceId, true);
        return controlJson(ok, "audio.input-device", ok ? "audio input device selected" : "audio input device unavailable");
    }

    if (basePath == "/control/queue/clear") {
        std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
        if (!g_chatboxQueue) return controlJson(false, "queue.clear", "queue unavailable");
        g_chatboxQueue->clear();
        g_runtime.setChatBoxSnapshot(g_chatboxQueue->snapshot());
        stt::pcLog(PcLogLevel::Info, "ChatBox", "Queue cleared");
        return controlJson(true, "queue.clear", "queue cleared");
    }

    if (basePath == "/control/queue/pause" || basePath == "/control/queue/resume") {
        bool paused = basePath == "/control/queue/pause";
        std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
        if (!g_chatboxQueue) return controlJson(false, paused ? "queue.pause" : "queue.resume", "queue unavailable");
        g_chatboxQueue->setPaused(paused);
        g_runtime.setChatBoxSnapshot(g_chatboxQueue->snapshot());
        stt::pcLog(PcLogLevel::Info, "ChatBox", paused ? "Queue paused" : "Queue resumed");
        return controlJson(true, paused ? "queue.pause" : "queue.resume", paused ? "queue paused" : "queue resumed");
    }

    if (basePath == "/control/error/clear") {
        g_runtime.clearLastError();
        stt::pcLog(PcLogLevel::Info, "Control", "Error cleared");
        return controlJson(true, "error.clear", "error cleared");
    }

    if (basePath == "/control/chatbox/clear") {
        if (!g_oscReady || g_chatboxDryRun) {
            g_runtime.setLastError("ChatBox clear unavailable");
            stt::pcLog(PcLogLevel::Warning, "ChatBox", "ChatBox clear unavailable");
            return controlJson(false, "chatbox.clear", "chatbox clear unavailable");
        }
        {
            std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
            g_oscSender.clearChatBox();
        }
        stt::pcLog(PcLogLevel::Info, "ChatBox", "ChatBox cleared");
        return controlJson(true, "chatbox.clear", "chatbox cleared");
    }

    return controlJson(false, "unknown", "unknown control path");
}

static bool reconnectPhone() {
    std::lock_guard<std::mutex> captureLock(g_liveCaptureMutex);
    if (g_finishingLiveSession) return false;
    stt::pcLog(PcLogLevel::Info, "Network", "Reconnect requested");
    closePhonePublication();
    g_networkClient.disconnect();
    g_runtime.setPhoneConnected(false);
    setTyping(false);
    g_vad.reset();
    g_buffer.clear();
    g_preRollBuffer.clear();
    clearVadPaddingSource();
    prepareAdbForward();
    bool ok = g_networkClient.connect(g_config.network.host, g_config.network.port, true,
                                      g_config.network.use_preferred_audio_capacity, g_config.network.stage_audio);
    ++g_captureGeneration;
    {
        std::lock_guard<std::mutex> lock(g_chatboxQueueMutex);
        ok = ok && g_networkClient.isConnected();
        g_chatboxSessionClosed = !ok;
    }
    if (ok) {
        g_networkClient.setTextCallback(onTextReceived);
        g_runtime.setPhoneConnected(true);
        g_runtime.clearLastError();
        stt::pcLog(PcLogLevel::Info, "Network", "Phone reconnected");
    } else {
        g_runtime.setPhoneConnected(false);
        g_runtime.setLastError("Failed to connect to phone");
        stt::pcLog(PcLogLevel::Error, "Network", "Phone reconnect failed");
    }
    return ok;
}

static bool prepareAdbForward() {
    if (g_config.network.mode == "wifi") return true;
    auto adb = stt::ensureAdbForward(g_config.network.port);
    if (adb.ok) return true;
    if (!adb.message.empty()) {
        g_runtime.setLastError(adb.message);
    }
    return false;
}

static std::string resolveVadModelPath() {
    if (g_config.vad.backend == "firered") {
        return g_config.vad.model;
    }
    try {
        auto path = stt::embeddedSileroVadPath();
        if (!path.empty()) {
            stt::pcLogf(PcLogLevel::Info, "VAD", "Using embedded model: %s", path.string().c_str());
            return path.string();
        }
    } catch (const std::exception& e) {
        stt::pcLogf(PcLogLevel::Warning, "VAD", "Embedded model unavailable: %s", e.what());
    }
    return g_config.vad.model;
}

static std::string resolveSileroFallbackVadModelPath() {
    try {
        auto path = stt::embeddedSileroVadPath();
        if (!path.empty()) {
            return path.string();
        }
    } catch (const std::exception& e) {
        stt::pcLogf(PcLogLevel::Warning, "VAD", "Embedded fallback model unavailable: %s", e.what());
    }
    return g_config.vad.fallback_model.empty() ? "models/silero_vad.onnx" : g_config.vad.fallback_model;
}

void setColor(int color) {
    SetConsoleTextAttribute(GetStdHandle(STD_OUTPUT_HANDLE), color);
}

void printHeader() {
    setColor(11);
    printf("\n");
    printf("============================================================\n");
    printf("       PocketVoice - Speech to ChatBox                     \n");
    printf("       SenseVoice-Large + QNN NPU                          \n");
    printf("============================================================\n");
    printf("\n");
    setColor(7);
}

BOOL WINAPI consoleHandler(DWORD fdwCtrlType) {
    if (fdwCtrlType == CTRL_C_EVENT || fdwCtrlType == CTRL_CLOSE_EVENT) {
        g_running = false;
        return TRUE;
    }
    return FALSE;
}

void onTextReceived(const stt::TextResult& result) {
    std::lock_guard<std::mutex> publicationLock(g_chatboxQueueMutex);
    if (g_chatboxSessionClosed) return;
    if (result.success) traceSegment("text_received", result.segment_id);
    if (!result.success || result.text.empty()) return;

    setTyping(false);
    const std::string sanitizedText = g_chatboxFormatter.sanitizeText(result.text);
    if (result.segment_id != 0) {
        printf("[Network] Text segment id: %u\n", result.segment_id);
    }
    {
        std::lock_guard<std::mutex> lock(g_mutex);
        g_lastText = sanitizedText;
        g_receivedText = true;
    }
    g_runtime.setLastText(sanitizedText, result.emotion);
    if (sanitizedText.find_first_not_of(" \t\r\n\f\v") != std::string::npos) {
        if (g_captureTiming.enabled() && result.segment_id) g_captureTiming.stableText(result.segment_id, sanitizedText);
        traceSegment("text_committed", result.segment_id);
    }
    g_textCv.notify_all();
    
    {
        std::lock_guard<std::mutex> lock(g_mutex);
        g_currentText.clear();
        g_currentEmotion = result.emotion;
    }

    sendChatBoxTextLocked(sanitizedText, result.emotion, result.segment_id);
}

static void setTyping(bool typing) {
    std::lock_guard<std::mutex> lock(g_typingMutex);
    if (!g_oscReady || g_chatboxDryRun) return;
    if (g_typingActive == typing) return;
    if (g_oscSender.sendTyping(typing)) {
        g_typingActive = typing;
        g_runtime.setTypingActive(typing);
    }
}

static void sendChatBoxTextLocked(const std::string& text, const std::string& emotion, uint32_t segmentId) {
    std::string emoji = stt::emotionToEmoji(stt::parseEmotion(emotion));
    auto chunks = g_chatboxFormatter.splitText(text);
    std::vector<std::string> finalTexts;
    for (const auto& chunk : chunks) {
        if (!g_chatboxFormatter.shouldSend(chunk)) {
            if (g_captureTiming.enabled()) g_captureTiming.fragment("formatter_duplicate", 0, segmentId, 0);
            printf("[ChatBox] Skipped duplicate\n");
            continue;
        }
        std::string finalText = chunk;
        if (!emoji.empty() && g_config.display.show_emotion_icon) {
            finalText = emoji + " " + finalText;
        }
        finalText = g_chatboxFormatter.formatMessage(finalText);
        if (g_chatboxDryRun) {
            printf("[ChatBox dry-run] %s\n", finalText.c_str());
            continue;
        }
        finalTexts.push_back(finalText);
    }

    if (!finalTexts.empty()) {
        if (g_chatboxQueue) {
            std::string packedPair;
            if (g_config.display.pack_expiring_chatbox && chunks.size() == 2 && finalTexts.size() == 2
                && (emoji.empty() || !g_config.display.show_emotion_icon)
                && text.find_first_of("\r\n\0", 0, 3) == std::string::npos
                && finalTexts[0].size() > chunks[0].size() && finalTexts[0].ends_with(chunks[0])
                && finalTexts[1].size() > chunks[1].size() && finalTexts[1].ends_with(chunks[1])) {
                auto candidate = g_chatboxFormatter.formatMessage(text);
                const int limit = (std::min)(144, g_config.display.max_text_length);
                if (candidate.size() <= static_cast<size_t>(4 * limit)) {
                    const int units = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, candidate.data(),
                                                          static_cast<int>(candidate.size()), nullptr, 0);
                    if (units > 0 && units <= limit) packedPair = std::move(candidate);
                }
            }
            const auto before = g_chatboxQueue->snapshot().pending_count;
            g_chatboxQueue->enqueue(finalTexts, segmentId, std::move(packedPair));
            if (g_chatboxQueue->snapshot().pending_count > before) traceSegment("osc_queued", segmentId);
            g_runtime.setChatBoxSnapshot(g_chatboxQueue->snapshot());
        }
    }

    if (!emotion.empty() && emotion != "NEUTRAL") {
        printf("[ChatBox] Emotion: %s %s\n", emotion.c_str(), emoji.c_str());
    }
}

static uint16_t readU16LE(const std::vector<uint8_t>& data, size_t offset) {
    return (uint16_t)(data[offset] | (data[offset + 1] << 8));
}

static uint32_t readU32LE(const std::vector<uint8_t>& data, size_t offset) {
    return (uint32_t)data[offset] |
           ((uint32_t)data[offset + 1] << 8) |
           ((uint32_t)data[offset + 2] << 16) |
           ((uint32_t)data[offset + 3] << 24);
}

static bool readWav16Mono(const std::string& path, std::vector<float>& samples, int& sampleRate,
                         bool auditReplaySource = false) {
    std::ifstream file(path, std::ios::binary);
    if (!file.is_open()) {
        printf("[WAV] Failed to open: %s\n", path.c_str());
        return false;
    }

    std::vector<uint8_t> data((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
    if (data.size() < 44 || std::string((char*)data.data(), 4) != "RIFF" ||
        std::string((char*)data.data() + 8, 4) != "WAVE") {
        printf("[WAV] Not a WAV file: %s\n", path.c_str());
        return false;
    }

    uint16_t format = readU16LE(data, 20);
    uint16_t channels = readU16LE(data, 22);
    sampleRate = (int)readU32LE(data, 24);
    uint16_t bitsPerSample = readU16LE(data, 34);
    if (format != 1 || channels != 1 || bitsPerSample != 16) {
        printf("[WAV] Expected PCM16 mono, got format=%u channels=%u bits=%u\n",
               format, channels, bitsPerSample);
        return false;
    }

    size_t offset = 12;
    size_t dataOffset = 0;
    uint32_t dataLength = 0;
    while (offset + 8 <= data.size()) {
        std::string chunkId((char*)data.data() + offset, 4);
        uint32_t chunkLength = readU32LE(data, offset + 4);
        if (chunkId == "data") {
            dataOffset = offset + 8;
            dataLength = chunkLength;
            break;
        }
        offset += 8 + chunkLength + (chunkLength % 2);
    }

    if (dataOffset == 0 || dataOffset + dataLength > data.size()) {
        printf("[WAV] data chunk not found or invalid\n");
        return false;
    }

    size_t count = dataLength / 2;
    samples.resize(count);
    for (size_t i = 0; i < count; ++i) {
        int16_t sample = (int16_t)readU16LE(data, dataOffset + i * 2);
        samples[i] = sample / 32768.0f;
    }
    if (auditReplaySource) g_captureTiming.replaySource(data, count);
    return true;
}

static int runWavMode(const std::string& wavPath) {
    std::vector<float> samples;
    int sampleRate = 0;
    if (!readWav16Mono(wavPath, samples, sampleRate)) {
        return 1;
    }
    if (sampleRate != 16000) {
        printf("[WAV] Expected 16000Hz, got %dHz\n", sampleRate);
        return 1;
    }

    printf("[WAV] Loaded %zu samples (%.2fs): %s\n",
           samples.size(), (float)samples.size() / sampleRate, wavPath.c_str());

    printf("[Network] Connecting to %s:%d...\n", g_config.network.host.c_str(), g_config.network.port);
    if (!g_networkClient.connect(g_config.network.host, g_config.network.port, false)) {
        printf("[Error] Failed to connect to phone\n");
        g_runtime.setPhoneConnected(false);
        g_runtime.setLastError("Failed to connect to phone");
        return 1;
    }
    g_runtime.setPhoneConnected(true);

    g_networkClient.setTextCallback(onTextReceived);
    auto sendStart = std::chrono::steady_clock::now();
    const auto segmentId = g_nextSegmentId.fetch_add(1);
    traceSegment("audio_send_begin", segmentId);
    g_networkClient.sendAudio(samples.data(), samples.size(), true, segmentId);
    printf("[Network] Sent WAV audio, waiting for text...\n");

    std::unique_lock<std::mutex> lock(g_mutex);
    bool gotText = g_textCv.wait_for(lock, std::chrono::seconds(30), [] { return g_receivedText; });
    std::string text = g_lastText;
    lock.unlock();

    g_networkClient.disconnect();
    g_runtime.setPhoneConnected(false);

    if (!gotText) {
        printf("[Error] Timed out waiting for text\n");
        return 1;
    }

    auto elapsedMs = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - sendStart
    ).count();
    printf("[Timing] PC send-to-text: %lld ms\n", (long long)elapsedMs);
    printf("[Text] %s\n", text.c_str());
    drainChatBoxQueue("WAV mode");
    return 0;
}

static int runWavVadMode(const std::string& wavPath, bool simulateLivePadding, bool realtime = false,
                         bool nonTargetInput = false) {
    if (nonTargetInput && !g_oscReady) {
        printf("[Error] Non-target replay requires an active OSC sender\n");
        return 1;
    }
    const char* mode = realtime ? "realtime-wav-vad" : simulateLivePadding ? "simulate-wav-vad" : "wav-vad";
    std::vector<float> samples;
    int sampleRate = 0;
    if (!readWav16Mono(wavPath, samples, sampleRate, realtime && g_captureTiming.enabled())) {
        return 1;
    }
    if (realtime && samples.empty()) {
        printf("[WAV] Real-time replay requires nonempty audio\n");
        return 1;
    }
    if (sampleRate != 16000) {
        printf("[WAV] Expected 16000Hz, got %dHz\n", sampleRate);
        return 1;
    }

    printf("[%s] Loaded %zu samples (%.2fs): %s\n",
           mode, samples.size(), (float)samples.size() / sampleRate, wavPath.c_str());

    g_preRollBuffer.setCapacitySeconds(kLiveRingBufferSeconds);

    std::string vadModelPath = resolveVadModelPath();
    if (!g_vad.init(vadModelPath,
                    g_config.vad.speech_threshold,
                    g_config.vad.end_silence_duration,
                    g_config.vad.min_speech_duration,
                    g_config.vad.max_speech_duration,
                    g_config.vad.backend,
                    resolveSileroFallbackVadModelPath())) {
        printf("[Error] Failed to initialize VAD\n");
        printf("  Model path: %s\n", vadModelPath.c_str());
        return 1;
    }

    if (!g_networkClient.connect(g_config.network.host, g_config.network.port, true,
                                 g_config.network.use_preferred_audio_capacity, g_config.network.stage_audio)) {
        printf("[Error] Failed to connect to phone\n");
        g_runtime.setPhoneConnected(false);
        g_runtime.setLastError("Failed to connect to phone");
        return 1;
    }
    g_runtime.setPhoneConnected(true);

    g_networkClient.setTextCallback(onTextReceived);
    g_vad.setCallbacks(nullptr, onSpeechSegment);
    configureAudioBuffer();
    auto sendStart = std::chrono::steady_clock::now();

    {
        std::lock_guard<std::mutex> lock(g_mutex);
        g_receivedText = false;
        g_lastText.clear();
        g_sentAudioCount = 0;
        g_vadSourceSamples = simulateLivePadding ? nullptr : &samples;
        g_applyVadPadding = true;
        g_preRollBuffer.clear();
    }

    if (realtime && g_captureTiming.enabled() && !g_captureTiming.replayOpened()) {
        printf("[Error] Could not record replay process memory\n");
        clearVadPaddingSource();
        return 1;
    }
    const size_t chunkSize = 1600;
    const auto replayStart = std::chrono::steady_clock::now();
    if (realtime && g_captureTiming.enabled()) g_captureTiming.replayProgress(0);
    std::chrono::milliseconds maxReplayLag{};
    const size_t samplesPerMinute = static_cast<size_t>(sampleRate) * 60;
    const size_t auditIntervalSamples = static_cast<size_t>(sampleRate) * 30;
    size_t replayedSamples = 0;
    size_t lastAuditedSamples = 0;
    const auto abortReplay = [&] {
        if (g_captureTiming.enabled() && replayedSamples > lastAuditedSamples)
            g_captureTiming.replayProgress(replayedSamples);
        printf("[Replay] aborted=phone_disconnected processed_samples=%zu planned_samples=%zu\n",
               replayedSamples, samples.size());
        g_networkClient.disconnect();
        g_runtime.setPhoneConnected(false);
        clearVadPaddingSource();
        drainChatBoxQueue("WAV mode");
        return 1;
    };
    for (size_t offset = 0; offset < samples.size(); offset += chunkSize) {
        size_t remaining = samples.size() - offset;
        size_t n = remaining < chunkSize ? remaining : chunkSize;
        if (realtime) {
            const auto elapsed = std::chrono::duration<double>((offset + n) / double(sampleRate));
            const auto due = replayStart + elapsed;
            std::this_thread::sleep_until(due);
            if (!g_networkClient.isConnected()) break;
            const auto lag = std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::steady_clock::now() - due);
            maxReplayLag = (std::max)(maxReplayLag, lag);
        }
        if (simulateLivePadding) {
            g_preRollBuffer.append(samples.data() + offset, n);
        }
        g_vad.process(samples.data() + offset, n);
        if (simulateLivePadding) {
            flushPendingLiveSegments(false, true);
        }
        if (realtime) {
            replayedSamples = offset + n;
            if (g_captureTiming.enabled() && (replayedSamples == samples.size() ||
                    offset / auditIntervalSamples != replayedSamples / auditIntervalSamples)) {
                g_captureTiming.replayProgress(replayedSamples);
                lastAuditedSamples = replayedSamples;
            }
            sendBufferedAudio();
            if (!g_networkClient.isConnected()) break;
            if (replayedSamples == samples.size() || offset / samplesPerMinute != replayedSamples / samplesPerMinute) {
                printf("[Replay] progress_samples=%zu mono_ms=%lld\n",
                       replayedSamples, static_cast<long long>(nowMillis()));
            }
        }
    }
    if (realtime) {
        if (replayedSamples != samples.size() || !g_networkClient.isConnected()) {
            return abortReplay();
        }
        const auto wallMs = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - replayStart).count();
        const auto startMs = std::chrono::duration_cast<std::chrono::milliseconds>(
            replayStart.time_since_epoch()).count();
        printf("[Replay] input_samples=%zu sample_rate=%d wall_ms=%lld max_lag_ms=%lld start_mono_ms=%lld\n",
               samples.size(), sampleRate, static_cast<long long>(wallMs),
               static_cast<long long>(maxReplayLag.count()), static_cast<long long>(startMs));
    }
    g_vad.flush();
    flushPendingLiveSegments(true);

    sendBufferedAudio(true);
    if (realtime && !g_networkClient.isConnected()) return abortReplay();

    if (nonTargetInput) {
        const bool complete = g_networkClient.audioCapacity().value_or(0) > 0 &&
                              g_networkClient.waitForQueuedAudio(std::chrono::seconds(30));
        g_networkClient.disconnect();
        g_runtime.setPhoneConnected(false);
        clearVadPaddingSource();
        drainChatBoxQueue("WAV mode");
        printf("[Replay] firered_evaluated_samples=%zu\n", g_vad.fireRedEvaluatedSamples());
        printf("[Replay] non_target_transport=%s\n", complete ? "complete" : "failed");
        return complete ? 0 : 1;
    }

    bool sentAnyAudio = false;
    {
        std::lock_guard<std::mutex> lock(g_mutex);
        sentAnyAudio = g_sentAudioCount > 0;
    }
    if (!sentAnyAudio) {
        printf("[WAV-VAD] No speech segment was emitted by VAD for this file\n");
        printf("[WAV-VAD] Try a louder/longer speech WAV or use --wav to bypass VAD\n");
        g_networkClient.disconnect();
        g_runtime.setPhoneConnected(false);
        clearVadPaddingSource();
        return 1;
    }

    if (g_networkClient.audioCapacity() && !g_networkClient.waitForQueuedAudio(std::chrono::seconds(30))) {
        printf("[Error] The phone could not finish all WAV segments\n");
        g_networkClient.disconnect();
        g_runtime.setPhoneConnected(false);
        clearVadPaddingSource();
        drainChatBoxQueue("WAV mode");
        return 1;
    }

    std::unique_lock<std::mutex> lock(g_mutex);
    bool gotText = g_textCv.wait_for(lock, std::chrono::seconds(30), [] { return g_receivedText; });
    std::string text = g_lastText;
    lock.unlock();

    g_networkClient.disconnect();
    g_runtime.setPhoneConnected(false);
    clearVadPaddingSource();

    if (!gotText) {
        printf("[Error] Timed out waiting for text\n");
        return 1;
    }

    auto elapsedMs = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - sendStart
    ).count();
    printf("[Timing] PC %s start-to-text: %lld ms\n", mode, (long long)elapsedMs);
    printf("[Text] %s\n", text.c_str());
    drainChatBoxQueue("WAV mode");
    return 0;
}

void addPaddedSegmentToBuffer(const stt::SpeechSegment& segment, const float* samples, size_t numSamples,
                              size_t sourceStart) {
    const uint64_t window = g_captureTiming.sourceSpans()
        ? g_captureTiming.vadWindow(g_captureGeneration.load(), segment.start_sample,
                                   segment.start_sample + segment.samples.size(),
                                   sourceStart, sourceStart + numSamples)
        : 0;
    const float segmentEnd = segment.start_time + segment.duration;

    printf("[VAD] Speech segment: %.2fs - %.2fs (%.2fs), padded %.2fs - %.2fs (%.2fs)\n",
           segment.start_time,
           segmentEnd,
           segment.duration,
           static_cast<double>(sourceStart) / kSampleRate,
           static_cast<double>(sourceStart + numSamples) / kSampleRate,
           (float)numSamples / kSampleRate);

    g_buffer.addSegment(samples, numSamples, sourceStart, window);
    sendBufferedAudio();
}

static void sendBufferedAudio(bool force) {
    if (const auto* problem = g_networkClient.checkAudioProblem()) {
        g_runtime.setLastError(problem);
    }
    if (!g_networkClient.isConnected()) {
        if (g_buffer.hasData()) {
            stt::pcLogf(stt::PcLogLevel::Warning, "Audio", "Discarding %d buffered segment(s): phone disconnected",
                        g_buffer.getSegmentCount());
            g_buffer.clear();
        }
        return;
    }
    if (force ? g_buffer.hasData() : g_buffer.shouldSend()) {
        const auto capacity = g_networkClient.audioCapacity();
        const auto preferred = g_networkClient.preferredAudioCapacity();
        const auto limit = preferred.value_or(capacity.value_or(0));
        std::vector<std::vector<stt::AudioSourceSpan>> sources;
        const bool audit = g_captureTiming.sourceSpans();
        auto chunks = g_buffer.getMergedAudioChunks(limit, limit ? stt::minimumRecognitionSamples : 0,
                                                    audit ? &sources : nullptr);
        g_buffer.clear();
        if (chunks.empty()) return;
        const auto count = static_cast<uint32_t>(chunks.size());
        const auto firstId = g_nextSegmentId.fetch_add(count);
        if (audit) {
            const auto generation = g_captureGeneration.load();
            for (uint32_t i = 0; i < count; ++i)
                g_captureTiming.audioPlan(firstId + i, generation, chunks[i], sources[i]);
        }
        if (!capacity) traceSegment("audio_send_begin", firstId);
        if (!g_networkClient.sendFinalAudio(std::move(chunks), firstId)) {
            g_runtime.setLastError("Phone audio queue could not accept the buffered segments");
            stt::pcLog(stt::PcLogLevel::Warning, "Network", "Buffered audio could not be submitted");
            return;
        }
        g_sentAudioCount += count;
        for (uint32_t i = 0; i < count; ++i) g_runtime.incrementSentAudioCount();
        printf("[Network] Submitted %u audio segment(s)\n", count);
    }
}

void flushPendingLiveSegments(bool force, bool recordedInput) {
    while (true) {
        PendingLiveSegment pending;
        {
            std::lock_guard<std::mutex> lock(g_mutex);
            if (g_pendingLiveSegments.empty()) return;
            const auto& front = g_pendingLiveSegments.front();
            if (!force && g_preRollBuffer.totalSamples() < front.paddedEnd
                && (recordedInput || std::chrono::steady_clock::now() < front.postRollDeadline)) return;
            pending = front;
            g_pendingLiveSegments.pop_front();
        }

        const size_t segmentEnd = pending.segment.start_sample + pending.segment.samples.size();
        const auto firstStoredSample = g_preRollBuffer.totalSamples() - g_preRollBuffer.sampleCount();
        auto postRoll = firstStoredSample <= segmentEnd
            ? g_preRollBuffer.getRange(segmentEnd, pending.paddedEnd) : std::vector<float>{};
        std::vector<float> paddedSamples;
        paddedSamples.reserve(pending.preRoll.size() + pending.segment.samples.size() + postRoll.size());
        paddedSamples.insert(paddedSamples.end(), pending.preRoll.begin(), pending.preRoll.end());
        paddedSamples.insert(paddedSamples.end(), pending.segment.samples.begin(), pending.segment.samples.end());
        paddedSamples.insert(paddedSamples.end(), postRoll.begin(), postRoll.end());
        if (!paddedSamples.empty()) {
            addPaddedSegmentToBuffer(pending.segment, paddedSamples.data(), paddedSamples.size(),
                                     pending.segment.start_sample - pending.preRoll.size());
        }
    }
}

static void finishLiveInputWindowLocked() {
    g_vad.flush();
    flushPendingLiveSegments(true);
    sendBufferedAudio(true);
    if (g_buffer.hasData()) {
        g_runtime.setLastError("Phone disconnected before buffered audio could be sent");
        stt::pcLog(PcLogLevel::Warning, "Audio", "Discarding unsent audio at the capture boundary");
        g_buffer.clear();
    }
    g_vad.reset();
    g_preRollBuffer.clear();
    ++g_captureGeneration;
}

static void finishLiveSession() {
    g_finishingLiveSession = true;
    const auto before = g_runtime.snapshot().chatbox.sent_count;
    {
        std::lock_guard<std::mutex> lock(g_liveCaptureMutex);
        g_runtime.setListeningActive(false);
        finishLiveInputWindowLocked();
    }
    setTyping(false);
    const bool negotiated = g_networkClient.audioCapacity().has_value();
    const bool audioDrained = negotiated && g_networkClient.waitForQueuedAudio(std::chrono::seconds(30), true);
    if (negotiated && !audioDrained) {
        g_runtime.setLastError("Phone did not finish queued audio before shutdown");
        stt::pcLog(PcLogLevel::Warning, "Shutdown", "Phone did not finish queued audio");
    }
    g_networkClient.disconnect();
    drainChatBoxQueue("Shutdown");
    stopChatBoxQueue();
    const auto final = g_runtime.snapshot().chatbox;
    const bool sentFinalText = final.sent_count > before && !final.last_sent_text.empty();
    if (g_oscReady && !sentFinalText) g_oscSender.clearChatBox();
    stt::pcLogf(PcLogLevel::Info, "Shutdown", "audio_drain=%s text_pending=%zu final_text_sent=%s",
                negotiated ? (audioDrained ? "complete" : "incomplete") : "unavailable",
                final.pending_count, sentFinalText ? "true" : "false");
}

void onSpeechSegment(const stt::SpeechSegment& segment) {
    setTyping(true);
    const size_t segmentEnd = segment.start_sample + segment.samples.size();
    const bool trim = g_config.vad.trim_forced_split_padding &&
        segment.samples.size() >= stt::minimumRecognitionSamples;
    const size_t preRollSamples = trim && segment.continues_forced_split ? 0 : kVadPreRollSamples;
    const size_t postRollSamples = trim && segment.ends_at_forced_split ? 0 : kVadPostRollSamples;
    const size_t paddedStart = segment.start_sample - (std::min)(segment.start_sample, preRollSamples);
    const size_t paddedEnd = segmentEnd + postRollSamples;

    std::vector<float> paddedSamples;
    const float* segmentData = segment.samples.data();
    size_t segmentSize = segment.samples.size();
    size_t sourceStart = segment.start_sample;
    bool deferLiveSegment = false;

    {
        std::lock_guard<std::mutex> lock(g_mutex);
        if (g_applyVadPadding && g_vadSourceSamples) {
            const size_t startSample = (std::min)(paddedStart, g_vadSourceSamples->size());
            const size_t endSample = (std::min)(paddedEnd, g_vadSourceSamples->size());
            if (endSample > startSample) {
                paddedSamples.assign(g_vadSourceSamples->begin() + startSample, g_vadSourceSamples->begin() + endSample);
                segmentData = paddedSamples.data();
                segmentSize = paddedSamples.size();
                sourceStart = startSample;
            }
        } else if (g_applyVadPadding) {
            auto preRoll = g_preRollBuffer.getRange(paddedStart, segment.start_sample);
            PendingLiveSegment pending;
            pending.segment = segment;
            pending.preRoll = std::move(preRoll);
            const size_t available = g_preRollBuffer.totalSamples();
            const size_t missing = paddedEnd > available ? paddedEnd - available : 0;
            pending.postRollDeadline = std::chrono::steady_clock::now() +
                std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                    std::chrono::duration<double>(static_cast<double>(missing) / kSampleRate));
            pending.paddedEnd = paddedEnd;
            g_pendingLiveSegments.push_back(std::move(pending));
            deferLiveSegment = true;
        }
    }

    if (deferLiveSegment) {
        return;
    }

    addPaddedSegmentToBuffer(segment, segmentData, segmentSize, sourceStart);
}

void simulateAudioInput() {
    printf("[Simulate] Running in simulation mode (no VRChat OSC)\n");
    printf("[Simulate] Reading from default microphone...\n\n");
    
    const int sampleRate = 16000;
    const int chunkSize = sampleRate / 10;
    std::vector<float> samples(chunkSize);
    
    while (g_running) {
        if (!g_runtime.snapshot().listening_active) {
            {
                std::lock_guard<std::mutex> lock(g_liveCaptureMutex);
                sendBufferedAudio();
            }
            Sleep(100);
            continue;
        }

        for (int i = 0; i < chunkSize; i++) {
            samples[i] = 0.0f;
        }
        
        static float phase = 0.0f;
        static bool generating = false;
        
        if (GetAsyncKeyState(VK_SPACE) & 0x8000) {
            generating = true;
            for (int i = 0; i < chunkSize; i++) {
                samples[i] = 0.3f * sinf(phase);
                phase += 2.0f * 3.14159f * 440.0f / sampleRate;
            }
        } else {
            generating = false;
            phase = 0.0f;
        }
        
        processLiveSamples(samples.data(), samples.size());
        {
            std::lock_guard<std::mutex> lock(g_liveCaptureMutex);
            sendBufferedAudio();
        }
        
        Sleep(100);
    }
}

static void processLiveSamples(const float* samples, size_t sampleCount,
                               const stt::WasapiCapture::PacketTiming* timing, uint64_t stream) {
    if ((!samples || sampleCount == 0) && !timing) return;
    const auto readGeneration = timing ? timing->generation_at_read : g_captureGeneration.load();
    std::lock_guard<std::mutex> lock(g_liveCaptureMutex);
    const auto generation = g_captureGeneration.load();
    const bool admitted = g_running && readGeneration == generation && g_runtime.snapshot().listening_active;
    if (timing && g_captureTiming.enabled()) {
        g_captureTiming.packet(stream, generation, admitted, g_preRollBuffer.totalSamples(), sampleCount, *timing);
    }
    if (!admitted) return;
    if (sampleCount == 0) return;
    g_preRollBuffer.append(samples, sampleCount);
    g_vad.process(samples, sampleCount);
    flushPendingLiveSegments(false);
}

static bool runWasapiAudioInput(bool loopback) {
    const auto mode = loopback ? stt::WasapiCapture::Mode::DefaultOutputLoopback
                               : stt::WasapiCapture::Mode::DefaultInput;
    refreshAudioInputSnapshot(loopback ? "loopback" : "capture");
    stt::pcLogf(PcLogLevel::Info, "Audio", "Starting Windows %s through WASAPI", loopback ? "output loopback" : "input");

    uint64_t auditStream = 0;
    while (g_running) {
        std::string selectedId;
        {
            std::lock_guard<std::mutex> lock(g_audioInputMutex);
            selectedId = g_selectedAudioDeviceId;
        }

        const auto stream = ++auditStream;
        if (!g_wasapiCapture.startWithPacketInfo(
            [stream](const float* samples, size_t count, const stt::WasapiCapture::PacketTiming& timing) {
                processLiveSamples(samples, count, &timing, stream);
            }, [] { return g_captureGeneration.load(); }, g_captureTiming.enabled(), mode, loopback ? "" : selectedId)) {
            g_runtime.setLastError("Failed to start WASAPI capture");
            stt::pcLog(PcLogLevel::Error, "Audio", "Failed to start WASAPI capture");
            return false;
        }

        bool restartRequested = false;
        while (g_running && g_wasapiCapture.isRunning()) {
            Sleep(100);
            {
                std::lock_guard<std::mutex> lock(g_liveCaptureMutex);
                if (g_runtime.snapshot().listening_active) flushPendingLiveSegments(false);
                sendBufferedAudio();
            }
            if (g_restartWasapiCapture.exchange(false)) {
                stt::pcLog(PcLogLevel::Info, "Audio", "Restarting WASAPI capture with selected input device");
                restartRequested = true;
                break;
            }
        }

        g_wasapiCapture.stop();
        if (const auto error = g_wasapiCapture.lastError(); !error.empty() && !restartRequested) {
            stt::pcLog(PcLogLevel::Error, "Audio", error);
            g_runtime.setLastError(error);
            return false;
        }
        refreshAudioInputSnapshot(loopback ? "loopback" : "capture");
        if (!g_running) break;
        if (restartRequested) {
            std::lock_guard<std::mutex> lock(g_liveCaptureMutex);
            finishLiveInputWindowLocked();
        }
        if (!restartRequested) {
            break;
        }
    }

    return true;
}

int main(int argc, char* argv[]) {
    enableDpiAwareness();
    SetConsoleOutputCP(65001);
    SetConsoleCP(65001);
    setvbuf(stdout, NULL, _IONBF, 0);  // unbuffered output for real-time console
    stt::pcLogger().configureDefaultFileSink();
    stt::pcLogf(PcLogLevel::Info, "Runtime", "PocketVoice PC starting; log=%s", stt::pcLogger().filePath().string().c_str());
    
    printHeader();
    
    if (auto config = stt::tryLoadConfig("config.json")) {
        g_config = std::move(*config);
    } else {
        stt::pcLogf(PcLogLevel::Warning, "Config", "Using defaults: %s", config.error().c_str());
    }
    
    stt::pcLogf(PcLogLevel::Info,
                "Config",
                "Effective configuration: speech_threshold=%.2f end_silence=%.2f merge_window=%.2f inter_segment_silence=%.2f network=%s:%d",
                g_config.vad.speech_threshold,
                g_config.vad.end_silence_duration,
                g_config.merge.window,
                g_config.merge.inter_segment_silence,
                g_config.network.host.c_str(),
                g_config.network.port);
    printf("\n");

    for (int i = 1; i < argc; ++i) {
        if (std::string(argv[i]) == "--chatbox-dry-run") {
            g_chatboxDryRun = true;
        }
    }
    bool useSimulationInput = false;
    bool useAudioLoopback = false;
    bool listAudioDevices = false;
    bool useWebView = true;
    bool nonTargetInput = false;
    bool timingAuditHashes = false;
    std::string selectedAudioDeviceId;
    std::filesystem::path timingAuditPath;
    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        if (arg == "--simulate-input") {
            useSimulationInput = true;
        }
        if (arg == "--audio-loopback") {
            useAudioLoopback = true;
        }
        if (arg == "--list-audio-devices") {
            listAudioDevices = true;
        }
        if (arg == "--no-webview") {
            useWebView = false;
        }
        if (arg == "--non-target-input") {
            nonTargetInput = true;
        }
        if (arg == "--timing-audit") {
            if (i + 1 >= argc || !timingAuditPath.empty() || !*argv[i + 1] ||
                std::string_view(argv[i + 1]).starts_with("--")) {
                printf("[Error] --timing-audit requires one new output file\n");
                return 1;
            }
            timingAuditPath = std::filesystem::path(argv[++i]);
        }
        if (arg == "--timing-audit-hashes") timingAuditHashes = true;
        if (arg == "--audio-device-id" && i + 1 < argc) {
            selectedAudioDeviceId = argv[++i];
        }
    }

    const bool realtimeWav = argc >= 3 && std::string_view(argv[1]) == "--realtime-wav-vad";
    if (nonTargetInput && !realtimeWav) {
        printf("[Error] --non-target-input requires --realtime-wav-vad\n");
        return 1;
    }
    if (timingAuditHashes && timingAuditPath.empty()) {
        printf("[Error] --timing-audit-hashes requires --timing-audit\n");
        return 1;
    }
    if (!timingAuditPath.empty()) {
        const std::string_view input = argc >= 2 ? argv[1] : "";
        if (useSimulationInput || listAudioDevices || input == "--wav" ||
            (input.ends_with("-wav-vad") && !realtimeWav)) {
            printf("[Error] --timing-audit requires live WASAPI capture or real-time WAV replay\n");
            return 1;
        }
        if (!g_captureTiming.open(timingAuditPath, useAudioLoopback, timingAuditHashes, realtimeWav)) {
            printf("[Error] Could not create the timing audit file\n");
            return 1;
        }
        g_networkClient.setAudioFlowObserver([](const char* event, uint64_t connection, uint32_t segment, size_t samples) {
            g_captureTiming.audioFlow(event, connection, segment, samples);
        });
    }

    if (listAudioDevices) {
        return listAudioDevicesAndExit();
    }

    if (!selectedAudioDeviceId.empty()) {
        if (useAudioLoopback) {
            stt::pcLog(PcLogLevel::Warning, "Audio", "--audio-device-id is ignored with --audio-loopback");
        } else if (!setSelectedAudioDevice(selectedAudioDeviceId, false)) {
            stt::pcLogf(PcLogLevel::Error, "Audio", "Selected device id was not found: %s", selectedAudioDeviceId.c_str());
            return 1;
        }
    }

    g_runtime.setRunning(true);
    g_runtime.setChatBoxDryRun(g_chatboxDryRun);
    g_runtime.setListeningActive(true);

    if (argc >= 3 && std::string(argv[1]) == "--wav") {
        prepareWavModeOutputs();
        int exitCode = runWavMode(argv[2]);
        stopChatBoxQueue();
        return exitCode;
    }

    if (argc >= 3 && std::string(argv[1]) == "--wav-vad") {
        prepareWavModeOutputs();
        int exitCode = runWavVadMode(argv[2], false);
        stopChatBoxQueue();
        return exitCode;
    }

    if (argc >= 3 && (std::string_view(argv[1]) == "--simulate-wav-vad" ||
                      std::string_view(argv[1]) == "--realtime-wav-vad")) {
        prepareWavModeOutputs();
        int exitCode = runWavVadMode(argv[2], true, realtimeWav, nonTargetInput);
        stopChatBoxQueue();
        if (g_captureTiming.enabled()) {
            g_networkClient.disconnect();
            if (!g_captureTiming.finish(exitCode == 0)) {
                printf("[Error] Could not complete the timing audit file\n");
                return 1;
            }
        }
        return exitCode;
    }
    prepareAdbForward();
    
    std::string vadModelPath = resolveVadModelPath();
    if (!g_vad.init(vadModelPath,
                g_config.vad.speech_threshold,
                g_config.vad.end_silence_duration,
                g_config.vad.min_speech_duration,
                g_config.vad.max_speech_duration,
                g_config.vad.backend,
                resolveSileroFallbackVadModelPath())) {
        stt::pcLog(PcLogLevel::Error, "VAD", "Failed to initialize VAD");
        printf("  Model path: %s\n", vadModelPath.c_str());
        printf("  Please ensure the model file exists\n");
        return 1;
    }
    
    g_vad.setCallbacks(nullptr, onSpeechSegment);
    configureAudioBuffer();
    g_preRollBuffer.setCapacitySeconds(kLiveRingBufferSeconds);
    {
        std::lock_guard<std::mutex> lock(g_mutex);
        g_applyVadPadding = true;
        g_vadSourceSamples = nullptr;
        g_preRollBuffer.clear();
    }
    
    g_chatboxFormatter.setMaxChars((size_t)g_config.display.max_text_length);

    if (!g_oscSender.init(g_config.osc.send.ip, g_config.osc.send.port)) {
        stt::pcLog(PcLogLevel::Warning, "OSC", "OSC sender initialization failed");
        g_oscReady = false;
    } else {
        g_oscReady = true;
    }
    g_runtime.setOscReady(g_oscReady);
    startChatBoxQueue();
    
    stt::pcLog(PcLogLevel::Info, "Network", "Connecting to phone");
    g_networkClient.setErrorCallback(onPhoneError);
    g_networkClient.setTextCallback(onTextReceived);
    
    if (!g_networkClient.connect(g_config.network.host, g_config.network.port, true,
                                 g_config.network.use_preferred_audio_capacity, g_config.network.stage_audio)) {
        stt::pcLog(PcLogLevel::Error, "Network", "Failed to connect to phone");
        g_runtime.setPhoneConnected(false);
        g_runtime.setLastError("Failed to connect to phone");
        stt::pcLog(PcLogLevel::Info, "Network", "Keep this window open and use Reconnect Phone after the phone is ready.");
    } else {
        g_runtime.setPhoneConnected(true);
        g_runtime.clearLastError();
    }
    g_audioLoopbackMode = useAudioLoopback;
    startStatusServer();
    startPcWebView(useWebView);
    
    SetConsoleCtrlHandler(consoleHandler, TRUE);
    
    printf("============================================================\n");
    setColor(10);
    printf(" Ready! Speak into your microphone\n");
    setColor(7);
    printf(" Press [Q] or [Ctrl+C] to quit\n");
    if (useSimulationInput) {
        printf(" Simulation input enabled: hold [Space] to generate tone\n");
    } else if (useAudioLoopback) {
        printf(" Audio loopback enabled: Windows playback is used as input\n");
    }
    printf("============================================================\n\n");
    printRuntimeSnapshot("ready");
    
    bool captureOk = true;
    if (useSimulationInput) {
        simulateAudioInput();
    } else {
        captureOk = runWasapiAudioInput(useAudioLoopback);
    }
    
    stt::pcLog(PcLogLevel::Info, "Shutdown", "Stopping");
    g_finishingLiveSession = true;
    stopPcWebView();
    stopStatusServer();

    finishLiveSession();
    g_runtime.setPhoneConnected(false);
    g_runtime.setListeningActive(false);
    g_runtime.setRunning(false);
    printRuntimeSnapshot("shutdown");
    
    setColor(10);
    stt::pcLog(PcLogLevel::Info, "Shutdown", "Complete");
    setColor(7);
    
    if (g_captureTiming.enabled() && !g_captureTiming.finish(captureOk)) {
        stt::pcLog(PcLogLevel::Error, "Audio", "Could not complete the timing audit file");
        return 1;
    }
    return captureOk ? 0 : 1;
}
