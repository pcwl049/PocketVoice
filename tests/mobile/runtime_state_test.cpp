#include "runtime_state.h"

#include <cassert>
#include <cstdio>
#include <string>
#include <vector>

int main() {
    stt::RuntimeState state;
    state.beginRecognizer(true);
    std::vector<float> audio{0.1f, -0.2f, 0.3f, 0.4f};

    auto miss = state.findCached(audio.data(), audio.size());
    assert(!miss.hit);

    state.recordRecognition(audio.data(), audio.size(), 16000, 18, "hello", "HAPPY", "Laughter");
    auto snapshot = state.snapshot();

    assert(snapshot.lastText == "hello");
    assert(snapshot.lastAudioMs == 0);
    assert(snapshot.lastRecognizeMs == 18);
    assert(snapshot.lastUpdatedMs > 0);
    assert(snapshot.history.size() == 1);
    assert(snapshot.history[0].text == "hello");
    assert(snapshot.history[0].recognizeMs == 18);
    assert(snapshot.history[0].cacheHit == false);

    auto disabledHit = state.findCached(audio.data(), audio.size());
    assert(!disabledHit.hit);

    state.setRecognitionCacheEnabled(true);
    state.recordRecognition(audio.data(), audio.size(), 16000, 18, "hello", "HAPPY", "Laughter");
    auto hit = state.findCached(audio.data(), audio.size());
    assert(hit.hit);
    assert(hit.text == "hello");
    assert(hit.emotion == "HAPPY");
    assert(hit.event == "Laughter");

    state.recordCacheHit(audio.data(), audio.size(), 16000, hit.text);
    snapshot = state.snapshot();
    assert(snapshot.cacheHits == 1);
    assert(snapshot.history.size() == 3);
    assert(snapshot.history[0].cacheHit == true);
    assert(snapshot.history[0].recognizeMs == 0);

    // Identical audio must miss for a fresh instance of the same backend.
    state.beginRecognizer(true);
    assert(!state.findCached(audio.data(), audio.size()).hit);
    assert(state.snapshot().history.size() == 3);
    state.recordRecognition(audio.data(), audio.size(), 16000, 22, "new", "NEUTRAL", "Speech");
    assert(state.findCached(audio.data(), audio.size()).text == "new");

    // A mixed route (such as AR1 with CPU fallback) neither reads nor fills cache.
    state.beginRecognizer(false);
    assert(!state.findCached(audio.data(), audio.size()).hit);
    state.recordRecognition(audio.data(), audio.size(), 16000, 22, "fallback", "NEUTRAL", "Speech");
    assert(!state.findCached(audio.data(), audio.size()).hit);
    assert(state.snapshot().lastText == "fallback");
    state.beginRecognizer(true);
    assert(!state.findCached(audio.data(), audio.size()).hit);

    state.recordRecognition(audio.data(), audio.size(), 16000, 22, "new", "NEUTRAL", "Speech");
    assert(state.findCached(audio.data(), audio.size()).hit);
    state.clearSession();
    assert(state.snapshot().lastText.empty());
    assert(state.snapshot().history.empty());
    assert(!state.findCached(audio.data(), audio.size()).hit);
    state.beginRecognizer(true);
    state.recordRecognition(audio.data(), audio.size(), 16000, 22, "next", "NEUTRAL", "Speech");
    assert(state.findCached(audio.data(), audio.size()).text == "next");
    state.setRecognitionCacheEnabled(false);
    state.setRecognitionCacheEnabled(true);
    assert(!state.findCached(audio.data(), audio.size()).hit);

    puts("runtime_state tests passed");
    return 0;
}
