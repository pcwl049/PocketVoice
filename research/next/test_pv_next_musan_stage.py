from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave

from pv_next_musan_review_pair import reconcile
from pv_next_musan_stage import REPOSITORY, REVISION, SCOPE, UPSTREAM, attributions, issue_reviews, pointer


ATTRIBUTION = b"""noise-sound-bible-0000
Title: Rain
License: Attribution 3.0
Recorded by Test Recorder
License: Attribution 3.0
http://soundbible.com/123-Rain.html
========================================================================
"""


class MusanSourceTests(unittest.TestCase):
    def test_repeated_matching_license_retains_the_source_recording(self):
        result = attributions(ATTRIBUTION)["noise-sound-bible-0000"]
        self.assertEqual(result["source_recording"], "soundbible:123")
        self.assertEqual(result["recorded_by"], "Test Recorder")
        self.assertEqual(result["declared_license"], "Attribution 3.0")

    def test_a_title_without_a_prefix_preserves_the_licensed_recording(self):
        result = attributions(ATTRIBUTION.replace(b"Title: Rain", b"Rain"))["noise-sound-bible-0000"]
        self.assertEqual(result["title"], "Rain")
        self.assertEqual(result["source_recording"], "soundbible:123")

    def test_missing_source_or_conflicting_license_is_ineligible(self):
        no_source = ATTRIBUTION.replace(b"http://soundbible.com/123-Rain.html", b"")
        conflict = ATTRIBUTION.replace(b"License: Attribution 3.0", b"License: Public Domain", 1)
        for raw in (no_source, conflict):
            self.assertIsNone(attributions(raw)["noise-sound-bible-0000"])

    def test_legacy_source_filenames_are_not_inferred_from_the_title(self):
        legacy = ATTRIBUTION.replace(b"noise-sound-bible-0000", b"Rain-SoundBible.com-123456789.wav")
        self.assertEqual(attributions(ATTRIBUTION + legacy).keys(), {"noise-sound-bible-0000"})

    def test_pinned_pointer_requires_size_and_digest_fields(self):
        raw = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\nsize 1000\n"
        self.assertEqual(pointer(raw), ("a" * 64, 1000))
        with self.assertRaisesRegex(ValueError, "Invalid SoundBible LFS fields"):
            pointer(raw.replace(b"oid sha256:", b""))
        with self.assertRaisesRegex(ValueError, "bounded"):
            pointer(raw.replace(b"1000", b"999999999"))

    def test_reviews_bind_to_the_packet_and_keep_exposure_unapproved(self):
        with TemporaryDirectory() as temp:
            packet = Path(temp)
            listening = packet / "listening"
            listening.mkdir()
            case = "0" * 20
            pcm = b"\0" * 32
            with wave.open(str(listening / (case + ".wav")), "wb") as wav:
                wav.setparams((1, 2, 16000, 16, "NONE", "not compressed"))
                wav.writeframes(pcm)
            clip = dict(case_id=case, source_recording="soundbible:123", samples=16, pcm_sha256=sha256(pcm).hexdigest())
            (packet / "SoundBible-LICENSE.txt").write_bytes(ATTRIBUTION)
            issue_reviews(packet, dict(scope=SCOPE, revision=REVISION, approved_exposure_seconds=0,
                                       upstream=UPSTREAM, mirror=REPOSITORY,
                                       license_sha256=sha256(ATTRIBUTION).hexdigest(),
                                       acquired_clips=1, clips=[clip]))
            first, second = listening / "review-a.json", listening / "review-b.json"
            with self.assertRaisesRegex(ValueError, "opaque, nonempty ID"):
                reconcile(packet, first, second)
            for path, name, interval in ((first, "a", [0, 12]), (second, "b", [4, 16])):
                reviewer = json.loads(path.read_bytes())
                self.assertNotIn("source_root", reviewer["entries"][0])
                reviewer["observer_id"] = name
                reviewer["entries"][0].update(decision="retain", retained_windows=[interval])
                path.write_text(json.dumps(reviewer), encoding="utf-8")
            result = reconcile(packet, first, second)
            self.assertEqual(result["recordings"][0]["agreed_intervals"], [(4, 12)])
            self.assertEqual(result["arbitration_required_count"], 1)
            self.assertEqual(result["candidate_consensus_seconds"], 0)
            self.assertEqual(result["pending_arbitration_overlap_seconds"], 8 / 16000)
            self.assertEqual(result["observed_g04_exposure_seconds"], 0)
            (packet / "SoundBible-LICENSE.txt").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "attribution index differs"):
                reconcile(packet, first, second)
