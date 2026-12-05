// Test the real Vad state machine through its public FireRed frame path.
// Model inference is replaced with deterministic classified frames.
#include "audio/vad.h"
#include "audio/firered_vad_ort.h"
#include "pc_logger.h"
#include "sherpa-onnx/c-api/c-api.h"
#include <array>
#include <cmath>
#include <cstdio>
#include <cstdlib>

namespace stt {
FireRedVadOrt::FireRedVadOrt() = default;
FireRedVadOrt::~FireRedVadOrt() = default;
bool FireRedVadOrt::init(const std::string&, float) { return true; }
std::vector<FireRedVadFrame> FireRedVadOrt::process(const float* samples, size_t count) {
    const bool speech = samples[0] != 0.0f;
    return {{{samples, samples + count}, speech ? 1.0f : 0.0f, speech}};
}
void FireRedVadOrt::reset() {}
void pcLog(PcLogLevel, const char*, std::string) {}
void pcLogf(PcLogLevel, const char*, const char*, ...) {}
}
extern "C" {
const SherpaOnnxVoiceActivityDetector* SherpaOnnxCreateVoiceActivityDetector(
    const SherpaOnnxVadModelConfig*, float) { std::abort(); }
void SherpaOnnxDestroyVoiceActivityDetector(const SherpaOnnxVoiceActivityDetector*) { std::abort(); }
void SherpaOnnxVoiceActivityDetectorAcceptWaveform(const SherpaOnnxVoiceActivityDetector*, const float*, int32_t) { std::abort(); }
int32_t SherpaOnnxVoiceActivityDetectorDetected(const SherpaOnnxVoiceActivityDetector*) { std::abort(); }
int32_t SherpaOnnxVoiceActivityDetectorEmpty(const SherpaOnnxVoiceActivityDetector*) { std::abort(); }
const SherpaOnnxSpeechSegment* SherpaOnnxVoiceActivityDetectorFront(const SherpaOnnxVoiceActivityDetector*) { std::abort(); }
void SherpaOnnxDestroySpeechSegment(const SherpaOnnxSpeechSegment*) { std::abort(); }
void SherpaOnnxVoiceActivityDetectorPop(const SherpaOnnxVoiceActivityDetector*) { std::abort(); }
void SherpaOnnxVoiceActivityDetectorFlush(const SherpaOnnxVoiceActivityDetector*) { std::abort(); }
void SherpaOnnxVoiceActivityDetectorReset(const SherpaOnnxVoiceActivityDetector*) { std::abort(); }
}

namespace {
constexpr size_t frameSamples = 400; // 25 ms at 16 kHz.
void frame(stt::Vad& vad, float value, int count = 1) {
    std::array<float, frameSamples> samples;
    samples.fill(value);
    while (count-- > 0) vad.process(samples.data(), samples.size());
}

bool continuousSilence() {
    stt::Vad vad;
    if (!vad.init("", 0.45f, 0.2f, 0.0f, 10.0f, "firered")) return false;
    std::vector<stt::SpeechSegment> segments;
    vad.setCallbacks({}, [&](const stt::SpeechSegment& seg) { segments.push_back(seg); });
    frame(vad, 1.0f, 4);
    frame(vad, 0.0f, 4);
    frame(vad, 2.0f, 4);
    frame(vad, 0.0f, 6);
    const bool stillOpen = segments.empty() && vad.isInSpeech();
    frame(vad, 0.0f, 3); // Clear threshold even with floating point rounding.
    const bool closed = segments.size() == 1 && !vad.isInSpeech();
    const bool retainedResumedSpeech = closed && segments[0].samples.size() >= 12 * frameSamples
        && segments[0].samples[8 * frameSamples] == 2.0f;
    std::printf("F03 continuous silence: %s (still_open=%d closed=%d resumed=%d segments=%zu)\n",
                stillOpen && closed && retainedResumedSpeech ? "PASS" : "FAIL",
                stillOpen, closed, retainedResumedSpeech, segments.size());
    return stillOpen && closed && retainedResumedSpeech;
}

bool forcedSplitStart() {
    stt::Vad vad;
    if (!vad.init("", 0.45f, 0.2f, 0.0f, 0.1f, "firered")) return false;
    std::vector<stt::SpeechSegment> segments;
    vad.setCallbacks({}, [&](const stt::SpeechSegment& seg) { segments.push_back(seg); });
    frame(vad, 0.0f, 2);
    frame(vad, 1.0f, 5); // Exceeds the inclusive 100 ms buffer allowance.
    const bool splitDuringSpeech = segments.size() == 1 && vad.isInSpeech();
    frame(vad, 2.0f, 3);
    vad.flush();
    const bool adjacent = segments.size() == 2
        && segments[0].start_sample == 2 * frameSamples
        && segments[1].start_sample == segments[0].start_sample + segments[0].samples.size()
        && std::fabs(segments[0].start_time - 0.05f) < 1e-5f
        && std::fabs(segments[1].start_time - segments[0].start_time - segments[0].duration) < 1e-5f
        && segments[0].samples.size() == 5 * frameSamples && segments[0].samples.back() == 1.0f
        && segments[1].samples.size() == 3 * frameSamples && segments[1].samples.front() == 2.0f
        && segments[0].ends_at_forced_split && !segments[0].continues_forced_split
        && !segments[1].ends_at_forced_split && segments[1].continues_forced_split;
    frame(vad, 0.0f, 2);
    frame(vad, 3.0f, 2);
    vad.flush();
    const bool newUtterance = segments.size() == 3 && !segments[2].continues_forced_split
        && !segments[2].ends_at_forced_split;
    frame(vad, 4.0f, 5);
    vad.flush(); // The forced cut consumed every sample before EOF.
    const bool closedAtCut = !vad.isInSpeech();
    frame(vad, 5.0f, 2);
    vad.flush();
    const bool noStaleContinuation = closedAtCut && segments.size() == 5
        && segments[3].ends_at_forced_split && !segments[4].continues_forced_split;
    std::printf("F03 forced split: %s (segments=%zu first=%.3f second=%.3f)\n",
                splitDuringSpeech && adjacent && newUtterance && noStaleContinuation ? "PASS" : "FAIL", segments.size(),
                segments.empty() ? -1.0f : segments[0].start_time,
                segments.size() < 2 ? -1.0f : segments[1].start_time);
    return splitDuringSpeech && adjacent && newUtterance && noStaleContinuation;
}

bool longSessionOffsets() {
    stt::Vad vad;
    if (!vad.init("", 0.45f, 0.2f, 0.0f, 10.0f, "firered")) return false;
    constexpr int silentFrames = 144003;
    std::vector<stt::SpeechSegment> segments;
    vad.setCallbacks({}, [&](const stt::SpeechSegment& seg) { segments.push_back(seg); });
    frame(vad, 0.0f, silentFrames);
    frame(vad, 1.0f, 3);
    vad.flush();
    const bool exact = segments.size() == 1 && segments[0].start_sample == silentFrames * frameSamples
        && segments[0].samples.size() == 3 * frameSamples;
    std::printf("F03 sample offset after one hour: %s\n", exact ? "PASS" : "FAIL");
    return exact;
}
}
int main() {
    const bool silence = continuousSilence();
    const bool split = forcedSplitStart();
    const bool longSession = longSessionOffsets();
    return silence && split && longSession ? 0 : 1;
}
