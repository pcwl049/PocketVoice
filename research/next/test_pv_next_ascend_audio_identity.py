from io import BytesIO
import random
import unittest
import wave

from pv_next_ascend_audio_identity import (ANCHOR_BYTES, active_anchors, aligned_offset,
                                           audio_identity, shared_spans)


class AscendAudioIdentityTests(unittest.TestCase):
    def test_same_pcm_in_different_wav_containers(self):
        buffer = BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\xfa\x02\x01")
        original = buffer.getvalue()
        extended = bytearray(original[:12] + b"JUNK\x04\x00\x00\x00test" + original[12:])
        extended[4:8] = (len(extended) - 8).to_bytes(4, "little")
        original_identity, _ = audio_identity(original)
        extended_identity, _ = audio_identity(bytes(extended))
        self.assertNotEqual(original_identity["wav_sha256"], extended_identity["wav_sha256"])
        self.assertEqual(original_identity["pcm_sha256"], extended_identity["pcm_sha256"])

    def test_shifted_subspan_matches_only_at_pcm_sample_boundary(self):
        audio = random.Random(13).randbytes(ANCHOR_BYTES * 2 + 4)
        candidate_offset, tail = active_anchors(audio)[-1]
        self.assertEqual(candidate_offset, ANCHOR_BYTES // 2 + 2)
        self.assertIsNone(aligned_offset(b"\x00" + tail + b"\x00", tail))
        self.assertEqual(active_anchors(b"\x00" * ANCHOR_BYTES), ())
        historical = b"\x00\x00" * 19 + tail + b"\x01\x00"
        matched = {}
        shared_spans(historical, {1: active_anchors(audio)}, matched, 42)
        self.assertEqual(matched, {1: dict(source_row=42, source_offset_samples=19,
                                          candidate_offset_samples=candidate_offset)})
        own = {}
        shared_spans(audio, {1: active_anchors(audio)}, own, 1, within_candidate=True)
        self.assertEqual(own, {})


if __name__ == "__main__":
    unittest.main()
