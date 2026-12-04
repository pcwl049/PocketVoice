#include "../../src/common/config.h"
#include <cassert>
#include <cstdio>

int main() {
    using stt::parseConfig;
    const stt::Config defaults;
    auto c = parseConfig(R"({"vad":{"silence_threshold":0.7},"osc":{"listen":{},"send":{"port":9999}},"network":{"port":27000},"merge":{"separator":"a,\"b}c"},"other":{"speech_threshold":0.8}})");
    assert(c && c->vad.silence_threshold == 0.7f && c->vad.speech_threshold == defaults.vad.speech_threshold);
    assert(c->osc.listen.port == defaults.osc.listen.port && c->osc.send.port == 9999);
    assert(c->network.port == 27000 && c->merge.separator == "a,\"b}c");
    assert(!c->network.use_preferred_audio_capacity);
    const auto optedIn = parseConfig(R"({"network":{"use_preferred_audio_capacity":true}})");
    assert(optedIn && optedIn->network.use_preferred_audio_capacity);
    assert(!parseConfig(R"({"network":{"use_preferred_audio_capacity":1}})"));
    assert(parseConfig("{}"));
    assert(!parseConfig("invalid"));
    assert(!parseConfig(R"({"network":[]})"));
    for (auto v : {"65536","0","1.25","\"18080x\"","false","1e80"}) {
        const auto err = parseConfig(std::string(R"({"network":{"port":)") + v + "}}");
        assert(!err && err.error().find("network.port") != std::string::npos);
    }
    assert(!parseConfig(R"({"vad":{"speech_threshold":1.01}})"));
    assert(!stt::tryLoadConfig("no-such-pocketvoice-config-for-test.json"));
    assert(stt::loadConfig("no-such-pocketvoice-config-for-test.json").network.port == defaults.network.port);
    std::puts("config_test passed");
}
