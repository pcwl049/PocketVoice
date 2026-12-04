#include "../../src/common/wire_codec.h"
#include <array>
#include <cassert>
#include <cstdio>

int main() {
    using namespace stt;
    using namespace stt::wire;
    // Golden independent byte sequences match the legacy JS writer:
    // BE header/format/id, LE float samples.
    const Packet audio{0x53,0x54,1,5,0,0,0,18, 0,0,0x3e,0x80,0,1,
                       0,0,0x80,0x3f,0,0,0,0xbf, 0xa1,0xb2,0xc3,0xd4};
    const std::array samples{1.f,-.5f};
    const auto encoded = encodeAudio(samples,16000,1,FLAG_FINAL|FLAG_HAS_SEGMENT_ID,0xa1b2c3d4);
    assert(encoded && *encoded == audio);
    const auto header = decodeHeader(asBytes(audio).first(8));
    assert(header && header->length == 18);
    auto a = decodeAudio(*header,asBytes(audio).subspan(8));
    assert(a && a->samples == std::vector<float>(samples.begin(),samples.end()));
    assert(a->sample_rate == 16000 && a->channels == 1 && a->isFinal() && !a->isCancel());
    assert(a->segment_id == 0xa1b2c3d4);
    const Packet cancel{0x53,0x54,1,2,0,0,0,6,0,0,0x3e,0x80,0,1};
    assert(encodeAudio({},16000,1,FLAG_CANCEL,99).value() == cancel);
    a = decodeAudio(*decodeHeader(asBytes(cancel).first(8)),asBytes(cancel).subspan(8));
    assert(a && a->isCancel() && !a->isFinal() && !a->hasSegmentId() && a->samples.empty());

    const Packet text{0x53,0x54,2,7,0,0,0,13, 0,0,0,3,0xe7,0x8c,0xab,1,1,0x81,0,0,1};
    const auto t = encodeText("猫",Emotion::Happy,AudioEvent::Speech,7,0x81000001);
    assert(t && *t == text);
    const auto th = decodeHeader(asBytes(text).first(8)).value();
    const auto msg = decodeText(th,asBytes(text).subspan(8));
    assert(msg && msg->text == "猫" && msg->hasEmotion() && msg->hasEvent());
    assert(msg->emotion == Emotion::Happy && msg->event == AudioEvent::Speech && msg->segment_id == 0x81000001);
    const Packet empty{0x53,0x54,2,0,0,0,0,6,0,0,0,0,0,0};
    assert(encodeText({},Emotion::Unknown,AudioEvent::Unknown,0,0).value() == empty);
    assert(decodeText(*decodeHeader(asBytes(empty).first(8)),asBytes(empty).subspan(8))->text.empty());

    assert(AudioMessage{}.header.length == 0 && TextMessage{}.header.length == 0);
    assert(!decodeHeader(asBytes(text).first(7)));
    auto bad = audio;
    bad[0] = 0; assert(!decodeHeader(asBytes(bad).first(8)));
    bad = audio; bad[7] = 17; assert(!decodeHeader(asBytes(bad).first(8)));
    bad = audio; bad[4] = 2; assert(!decodeHeader(asBytes(bad).first(8)));
    assert(!decodeAudio(*header,asBytes(audio).subspan(9)));
    bad = audio; bad[12] = bad[13] = 0; assert(!decodeAudio(*header,asBytes(bad).subspan(8)));
    bad = text; bad[11] = 4; assert(!decodeText(th,asBytes(bad).subspan(8)));
    bad = text; bad[11] = 2; assert(!decodeText(th,asBytes(bad).subspan(8)));
    const Packet capacity{0x53,0x54,5,0,0,0,0,8, 'P','V',1,2,0,1,0xf4,0};
    assert(encodeControl(ControlKind::CapacityReply, 128000) == capacity);
    auto ctrl = decodeControl(decodeHeader(asBytes(capacity).first(8)).value(), asBytes(capacity).last(8));
    assert(ctrl && ctrl->kind == ControlKind::CapacityReply && ctrl->value == 128000);
    const Packet accepted{0x53,0x54,5,0,0,0,0,8, 'P','V',1,8,0x10,0x20,0x30,0x40};
    assert(encodeControl(ControlKind::Accepted, 0x10203040) == accepted);
    ctrl = decodeControl(decodeHeader(asBytes(accepted).first(8)).value(), asBytes(accepted).last(8));
    assert(ctrl && ctrl->kind == ControlKind::Accepted && ctrl->value == 0x10203040);
    const Packet preferred{0x53,0x54,5,0,0,0,0,8, 'P','V',1,10,0,1,0x86,0x9f};
    assert(encodeControl(ControlKind::PreferredCapacityReply, 99999) == preferred);
    ctrl = decodeControl(decodeHeader(asBytes(preferred).first(8)).value(), asBytes(preferred).last(8));
    assert(ctrl && ctrl->kind == ControlKind::PreferredCapacityReply && ctrl->value == 99999);
    for (const auto& invalid : {encodeControl(ControlKind::CapacityRequest, 1),
                                encodeControl(ControlKind::ProfileRequest, 1),
                                encodeControl(ControlKind::PreferredCapacityRequest, 1),
                                encodeControl(ControlKind::PreferredCapacityReply, 4799),
                                encodeControl(ControlKind::CapacityReply, maxFinalSamples + 1)}) {
        assert(!decodeControl(decodeHeader(asBytes(invalid).first(8)).value(), asBytes(invalid).last(8)));
    }
    const auto profile = encodeProfileOffer({"qwen3_asr_ar1_qnn", 2048, 256, 64});
    assert(profile);
    const auto profileHeader = decodeHeader(asBytes(*profile).first(8)).value();
    const auto configured = decodeProfileOffer(profileHeader, asBytes(*profile).subspan(8));
    assert(configured && configured->backend == "qwen3_asr_ar1_qnn" &&
           configured->modelWidth == 2048 && configured->contextTokens == 256 && configured->maxNewTokens == 64);
    assert(!decodeProfileOffer(profileHeader, asBytes(*profile).subspan(9)));
    assert(!encodeProfileOffer({"invalid/path", 0, 0, 0}));
    assert(!encodeProfileOffer({"qwen3_asr_ar1_qnn", 1024, 64, 128}));
    auto rejected = encodeAudioRejection({0x10203040, AudioFailure::Capacity});
    const auto rejectionHeader = decodeHeader(asBytes(rejected).first(8)).value();
    const auto outcome = decodeAudioRejection(rejectionHeader, asBytes(rejected).subspan(8));
    assert(outcome && outcome->segmentId == 0x10203040 && outcome->reason == AudioFailure::Capacity);
    rejected.back() = 99;
    assert(!decodeAudioRejection(rejectionHeader, asBytes(rejected).subspan(8)));
    std::puts("wire_codec_test passed");
}
