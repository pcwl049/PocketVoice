import random
import unittest

from pv_next_ascend_audio_identity import ANCHOR_BYTES
from pv_next_librispeech_audio_identity import shared_audio


class LibriSpeechAudioIdentityTests(unittest.TestCase):
    def test_offset_crops_quarantine_both_sides_of_internal_collision(self):
        noise = random.Random(20261204)
        shared = noise.randbytes(ANCHOR_BYTES)
        internal = noise.randbytes(ANCHOR_BYTES)
        history = {"used": noise.randbytes(46) + shared}
        candidates = {"crop": shared, "first": internal, "second": noise.randbytes(30) + internal,
                      "silent": bytes(ANCHOR_BYTES)}

        result = shared_audio(history, candidates)

        self.assertEqual(result["candidates_with_active_anchors"], 3)
        self.assertEqual(result["historical_matches"], {
            "crop": {"source_row": "used", "source_offset_samples": 23, "candidate_offset_samples": 0},
        })
        self.assertEqual(result["quarantined_utterances"], ["crop", "first", "second"])
