"""Synthetic R01 controls: no recordings, datasets, downloads, or SDK required."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import pv_next_eval as ev


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def row(uid, split="development", **updates):
    return {
        "dataset_name": "synthetic-fixtures",
        "upstream_url": "https://example.test/data",
        "upstream_revision": "fixture-v1",
        "license_snapshot": "Synthetic test fixture",
        "archive_name": "example",
        "archive_sha256": sha("archive"),
        "source_split": "fixture",
        "utterance_id": uid,
        "original_recording_id": f"original-{uid}",
        "parent_recording_id": None,
        "true_speaker_id": f"speaker-{uid}",
        "dialogue_pair_id": None,
        "chapter_id": None,
        "session_id": None,
        "session_id_basis": None,
        "recorded_at": None,
        "recording_date_evidence": None,
        "audio_sha256": sha(uid),
        "original_audio_sha256": sha(f"original-{uid}"),
        "original_format": "PCM16",
        "sample_rate": 16000,
        "channels": 1,
        "start_sample": 0,
        "end_sample": 16000,
        "duration_ms": 1000,
        "language_tags": ["zh"],
        "speaking_style": "synthetic",
        "input_device": "synthetic",
        "acoustic_condition": "synthetic",
        "reference_text_path": f"{uid}.txt",
        "reference_version": "v1",
        "reference_sha256": sha("你好"),
        "annotation_method": "synthetic",
        "qc_status": "checked",
        "research_role": "D-dev",
        "split": split,
        "split_group_id": f"group-{uid}",
        "split_hash": None,
        "adaptation_visibility": "none",
        "allowed_memory_cutoff": None,
        **updates,
    }


class ManifestTests(unittest.TestCase):
    def test_hash_order_and_tamper(self):
        a = row("a", true_speaker_id=["speaker-C", "speaker-A"], language_tags=["en", "zh"])
        b = row("b", "confirmation", research_role="D-core")
        _, digest = ev.validate_manifest([a, b])
        a.update(true_speaker_id=["speaker-A", "speaker-C"], language_tags=["zh", "en"], split_hash=digest)
        b.update(split_hash=digest)
        _, digest2 = ev.validate_manifest([b, a])
        self.assertEqual(digest, digest2)
        with self.assertRaisesRegex(ValueError, "canonical manifest hash"):
            ev.validate_manifest([a, {**b, "end_sample": 16001}])

    def test_recording_parent_and_digest_leakage(self):
        original = row("a")
        for change, reason in [
            ({"original_recording_id": original["original_recording_id"],
              "original_audio_sha256": original["original_audio_sha256"]}, "recording leakage"),
            ({"parent_recording_id": original["original_recording_id"]}, "recording leakage"),
            ({"original_audio_sha256": original["original_audio_sha256"]}, "digest leakage"),
            ({"audio_sha256": original["audio_sha256"], "dataset_name": "alias-corpus"}, "digest leakage"),
            ({"audio_sha256": original["original_audio_sha256"]}, "digest leakage"),
            ({"split_group_id": original["split_group_id"]}, "split_group leakage"),
        ]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, reason):
                ev.validate_manifest([original, row("b", "confirmation", **change)])

    def test_session_dialogue_speaker_leakage(self):
        for metadata, reason in [
            ({"session_id": "session-X", "session_id_basis": "operator log"}, "session leakage"),
            ({"dialogue_pair_id": "dialogue-X"}, "dialogue leakage"),
            ({"true_speaker_id": ["speaker-X", "speaker-Y"]}, "speaker leakage"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                other = {"true_speaker_id": "speaker-Y"} if reason.startswith("speaker") else metadata
                ev.validate_manifest([row("a", **metadata), row("b", "confirmation", **other)])
        # Both legitimately unknown sessions, same chapter label, independent speakers.
        ev.validate_manifest([row("a", chapter_id="chapter-X"), row("b", "confirmation", chapter_id="chapter-X")])

    def test_provenance_fail_closed(self):
        for update, reason in [
            ({"archive_sha256": "LATEST"}, "archive_sha256"),
            ({"upstream_revision": ""}, "upstream_revision"),
            ({"license_snapshot": None}, "license_snapshot"),
            ({"true_speaker_id": None}, "true_speaker_id"),
            ({"session_id": "inferred-from-chapter"}, "session_id_basis"),
            ({"end_sample": 8}, "duration_ms"),
            ({"research_role": "D-regression"}, "regression split"),
            ({"research_role": "D-core"}, "confirmation split"),
            ({"allowed_memory_cutoff": "2026-12-03T00:00+00:00"}, "memory cutoff"),
        ]:
            with self.subTest(update=update), self.assertRaisesRegex(ValueError, reason):
                ev.validate_manifest([row("a", **update)])
        with self.assertRaisesRegex(ValueError, "duplicate utterance"):
            ev.validate_manifest([row("a"), row("a")])
        with self.assertRaisesRegex(ValueError, "empty manifest"):
            ev.validate_manifest([])
        broken = row("a")
        del broken["session_id"]
        with self.assertRaisesRegex(ValueError, "explicit null"):
            ev.validate_manifest([broken])

    def test_approved_capture_provenance_is_local_and_still_checks_leakage(self):
        capture = row("local", "confirmation", research_role="D-core", dataset_name="approved_capture",
                      upstream_url="urn:pocketvoice:capture:batch-01",
                      true_speaker_id=["capture-a", "capture-b"])
        self.assertEqual(ev.validate_manifest([capture])[0]["local"], capture)
        with self.assertRaisesRegex(ValueError, "speaker leakage"):
            ev.validate_manifest([capture, row("dev", true_speaker_id="capture-b")])
        for fields in (
            {"dataset_name": "public-corpus"},
            {"upstream_url": "urn:pocketvoice:capture:batch-01?contact=name"},
            {"upstream_url": "file:///private/voice.wav"},
        ):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "upstream_url"):
                ev.validate_manifest([{**capture, **fields}])


class ScoringTests(unittest.TestCase):
    def test_normalization_and_operations(self):
        self.assertEqual(ev.normalize("ＡＢ-12，𠮷野", "MER"), ["ab", "12", "𠮷", "野"])
        self.assertEqual(ev.normalize("ＡＢ-12，𠮷野", "CER"), ["a", "b", "1", "2", "𠮷", "野"])
        self.assertEqual(ev.normalize(" CAFÉ, Straße. ", "WER"), ["café", "strasse"])
        self.assertEqual(ev.normalize("hello world呀", "WER"), ["hello", "world", "呀"])
        self.assertEqual(ev.edits(["a", "b", "c"], ["a", "x", "c", "d"]), (1, 0, 1))
        self.assertEqual(ev.edits(["a", "b"], []), (0, 2, 0))
        with self.assertRaisesRegex(ValueError, "U\\+3042"):
            ev.normalize("not scored あ", "MER")
        with self.assertRaises(ValueError):
            ev.normalize(None, "CER")

    def test_rates_micro_aggregate_without_cross_metric_pooling(self):
        # Escapes in source make tests independent of the host PowerShell code page.
        texts = {"z1": "\u4f60\u597d", "z2": "\u7532\u4e59\u4e19\u4e01",
                 "e": "OPEN the door", "m": "\u6253\u5f00 VRChat"}
        rows = [row(uid, reference_sha256=sha(ref), language_tags=(
            ["en"] if uid == "e" else ["zh", "en"] if uid == "m" else ["zh"]
        )) for uid, ref in texts.items()]
        index, _ = ev.validate_manifest(rows)
        answers = {"z1": "", "z2": texts["z2"], "e": "open door", "m": "\u6253\u5f00 VR"}
        predictions = [dict(utterance_id=uid, audio_sha256=sha(uid), raw_text=raw)
                       for uid, raw in answers.items()]
        with patch.object(Path, "resolve", autospec=True, side_effect=lambda p, **kw: p), \
             patch.object(Path, "is_dir", return_value=True), \
             patch.object(Path, "read_bytes", autospec=True, side_effect=lambda p: texts[p.stem].encode()):
            actual = ev.score(index, predictions, Path.cwd())
        self.assertEqual(set(actual["metrics"]), {"CER", "MER", "WER"})
        for metric in ("CER", "WER", "MER"):
            self.assertAlmostEqual(actual["metrics"][metric]["rate"], 1 / 3)
        self.assertEqual(actual["metrics"]["CER"]["reference_units"], 6)
        self.assertEqual(actual["metrics"]["CER"]["deletions"], 2)
        self.assertEqual(actual["metrics"]["MER"]["substitutions"], 1)

    def test_strict_predictions_and_references(self):
        rec = row("a")
        prediction = dict(utterance_id="a", audio_sha256=sha("a"), raw_text="")
        for data, reason in [
            ([], "missing 1"),
            ([{**prediction, "raw_text": None}], "raw_text"),
            ([{**prediction, "audio_sha256": sha("wrong")}], "audio_sha256"),
            ([{**prediction, "summary": 0}], "schema"),
            ([prediction, prediction], "duplicate"),
            ([{**prediction, "utterance_id": "b"}], "unknown"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                ev.score({"a": rec}, data, Path.cwd())
        with self.assertRaisesRegex(ValueError, "stay under"):
            ev.reference_text(Path.cwd(), {**rec, "reference_text_path": "../other.txt"})
        with patch.object(Path, "resolve", autospec=True, side_effect=lambda p, **kw: p), \
             patch.object(Path, "read_bytes", return_value=b"changed"):
            with self.assertRaisesRegex(ValueError, "reference_sha256 mismatch"):
                ev.reference_text(Path.cwd(), rec)

    def test_cli_freeze_mismatch_never_loads_predictions(self):
        rec = row("a")
        with patch.object(ev, "load_jsonl", return_value=iter([rec])) as loader, redirect_stderr(StringIO()) as err:
            status = ev.main(["score", "--manifest", "data", "--split", "development",
                              "--split-hash", sha("wrong"), "--reference-root", "r", "--predictions", "p"])
        self.assertEqual(status, 2)
        self.assertIn("expected split hash", err.getvalue())
        loader.assert_called_once_with(Path("data"))

    def test_make_splits_cli(self):
        with patch.object(ev, "load_jsonl", return_value=iter([row("b"), row("a")])), redirect_stdout(StringIO()) as out:
            self.assertEqual(ev.main(["make-splits", "--manifest", "data"]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["splits"]["development"], ["a", "b"])
        self.assertTrue(ev.valid_hash(data["split_hash"]))

    def test_duplicate_json_key(self):
        with patch.object(Path, "open", return_value=StringIO('{"a": 1, "a": 2}\n')):
            with self.assertRaisesRegex(ValueError, "fixture.jsonl:1: duplicate JSON field"):
                list(ev.load_jsonl(Path("fixture.jsonl")))


if __name__ == "__main__":
    unittest.main()
