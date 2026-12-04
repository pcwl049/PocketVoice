import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from pv_next_calibration_accuracy import accuracy_spec, score_accuracy
from pv_next_decisions import read_json
from pv_next_targeted import ACOUSTIC
from test_pv_next_eval import sha


class CalibrationAccuracyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.policy, _ = read_json(Path(__file__).parent / "configs" / "gates.json")
        ids = [f"clip-{i}" for i in range(30)]
        self.accuracy = dict(target=ACOUSTIC, utterance_ids=ids, acoustic_conditions=["noise"], min_baseline_errors=20,
                             min_clusters=30, resamples=100, seed=33, reference_root="references")
        references = self.root / "references"
        references.mkdir()
        self.targets, self.metadata = {}, {}
        self.runs = {"baseline": {}, "candidate": {}}
        self.predictions = {"baseline": [], "candidate": []}
        for uid in ids:
            ref = uid + ".txt"
            (references / ref).write_bytes(b"hello")
            self.targets[uid] = dict(reference_text_path=ref, reference_sha256=sha("hello"), acoustic_condition="noise")
            self.metadata[uid] = dict(group=uid, speaker=uid)
            for arm in self.runs:
                raw = "goodbye" if arm == "baseline" else "hello"
                identity = dict(run_id=arm, audio_sha256=sha(uid))
                self.runs[arm][uid] = dict(**identity, terminal="text", raw_text_sha256=sha(raw))
                self.predictions[arm].append(dict(**identity, utterance_id=uid, raw_text=raw))

    def score(self, *, modify_file_after_receipt=False):
        receipts = {}
        for arm, records in self.predictions.items():
            source = self.root / f"{arm}.jsonl"
            data = "".join(json.dumps(item) + "\n" for item in records).encode("utf-8")
            source.write_bytes(data)
            receipts[arm] = dict(path=source.name, sha256=hashlib.sha256(data).hexdigest())
        spec = accuracy_spec(self.policy, dict(accuracy=self.accuracy), dict(accuracy=receipts),
                             self.root, {"speakers": 30}, self.targets)
        if modify_file_after_receipt:
            (self.root / "candidate.jsonl").write_bytes(b"later replacement")
        return score_accuracy(spec, self.root, self.targets, self.metadata, self.runs)

    def test_acoustic_accuracy_uses_paired_clusters_and_retains_failed_requests(self):
        decision, _, measurement = self.score()
        self.assertEqual((decision, measurement["baseline_errors"], measurement["candidate_errors"]), ("pass", 30, 0))
        self.runs["candidate"]["clip-0"].update(terminal="failed", raw_text_sha256=None)
        self.predictions["candidate"][0]["raw_text"] = ""
        _, _, measurement = self.score()
        self.assertEqual(measurement["candidate_errors"], 1)
        self.predictions["candidate"].pop(0)
        with self.assertRaisesRegex(ValueError, "dropped a measured request"):
            self.score()

    def test_same_size_substituted_text_and_reference_are_refused(self):
        self.predictions["candidate"][0]["raw_text"] = "hallo"
        with self.assertRaisesRegex(ValueError, "differs from the observed terminal"):
            self.score()
        self.predictions["candidate"][0]["raw_text"] = "hello"
        (self.root / "references" / "clip-0.txt").write_bytes(b"hallo")
        with self.assertRaisesRegex(ValueError, "reference_sha256 mismatch"):
            self.score()

    def test_verified_snapshot_and_frozen_acoustic_labels(self):
        self.assertEqual(self.score(modify_file_after_receipt=True)[0], "pass")
        self.targets["clip-0"]["acoustic_condition"] = "clean"
        with self.assertRaisesRegex(ValueError, "frozen acoustic conditions"):
            self.score()


if __name__ == "__main__":
    unittest.main()
