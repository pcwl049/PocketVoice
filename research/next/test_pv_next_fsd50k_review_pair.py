from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
import wave

from pv_next_fsd50k_review_pair import reconcile
from pv_next_negative_eval_metadata import FAMILIES


class FsdReviewTests(unittest.TestCase):
    def put(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        listening = self.root / "listening"
        listening.mkdir()
        clips = []
        self.entries = []
        for index, family in enumerate(category for category in FAMILIES for _ in range(4)):
            uid = f"{index:020x}"
            wav = listening / f"{uid}.wav"
            pcm = struct.pack("<8h", *range(index, index + 8))
            with wave.open(str(wav), "wb") as writer:
                writer.setparams((1, 2, 44100, 8, "NONE", "PCM"))
                writer.writeframes(pcm)
            checksum = sha256(pcm).hexdigest()
            clips.append(dict(review_id=uid, official_clip_id=str(index), member=f"FSD50K.eval_audio/{index}.wav",
                              category=family, uploader_group_sha256=sha256(uid.encode()).hexdigest(),
                              sample_rate=44100, frames=8, wav_sha256=sha256(wav.read_bytes()).hexdigest(),
                              pcm_sha256=checksum))
            self.entries.append(dict(id=uid, wav=wav.name, sample_rate=44100, source_window=[0, 8],
                                     pcm_sha256=checksum, decision="retain"))
        receipt = self.put("source-receipts.json", dict(scope="provisional listening pilot, no approved exposure",
                                                      approved_exposure_seconds=0, human_review_complete=False, clips=clips))
        self.digest = sha256(receipt.read_bytes()).hexdigest()

    def review(self, observer, start, end, **kwargs):
        record = dict(observer_id=observer, source_receipt_sha256=self.digest,
                      entries=[dict(row, retained_windows=[[start, end]]) for row in self.entries])
        return self.put(f"review-{observer}.json", dict(record, **kwargs))

    def test_uses_original_44100_hz_sample_coordinates(self):
        report = reconcile(self.root, self.review("first", 0, 5), self.review("second", 3, 8))
        self.assertEqual(report["candidate_consensus_seconds"], 32 / 44100)
        self.assertEqual(report["observed_g04_exposure_seconds"], 0)
        self.assertTrue(all(row["needs_arbitration"] for row in report["recordings"]))
        self.assertEqual(report["arbitration_required_count"], 16)

    def test_rejects_mismatched_packet_rate_and_modified_source(self):
        first = self.review("first", 0, 5)
        with self.assertRaisesRegex(ValueError, "different source packet"):
            reconcile(self.root, first, self.review("second", 3, 8, source_receipt_sha256="f" * 64))
        self.entries[0]["sample_rate"] = 16000
        with self.assertRaisesRegex(ValueError, "originally issued file"):
            reconcile(self.root, first, self.review("second", 3, 8))
        self.entries[0]["sample_rate"] = 44100
        (self.root / "listening" / self.entries[0]["wav"]).write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "Listening WAV changed"):
            reconcile(self.root, first, self.review("second", 3, 8))


if __name__ == "__main__":
    unittest.main()
