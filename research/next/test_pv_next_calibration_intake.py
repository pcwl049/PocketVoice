"""Validate D-adapt cohort binding using metadata with no audio or transcripts."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from pv_next_calibration_intake import SCHEMA, bind_confirmation, parse_metadata
from test_pv_next_eval import row, sha


def capture(uid, role):
    early = role == "calibration"
    date = "2026-01-01" if early else "2026-01-02"
    hour = "00" if early else "01"
    cutoff = "2026-01-01T00:05:00Z"
    end = f"{date}T{hour}:05:00Z"

    def ticket(kind, **binding):
        identity = f"{kind}-{uid}"
        return dict(kind=kind, id=identity, sha256=sha(identity), **binding)

    evidence = {
        "purpose_rights": ticket("purpose_rights", role=role, purpose=f"offline_{role}", source_revision="v1"),
        "recording_date": ticket("recording_date", recording=uid, date=date, offset_minutes=0),
        "session": ticket("session", recording=uid, session=uid, session_end=end),
    }
    entry = dict(id=uid, role=role, speaker="speaker", group="speaker-group", recording=uid,
                 source_revision="v1", audio_identity=sha(uid), root_recording=uid,
                 root_start_ms=0, root_end_ms=300_000, start=f"{date}T{hour}:00:00Z", end=end,
                 session=uid, session_end=end, allowed_memory_cutoff=cutoff, evidence=evidence,
                 label_visibility="none" if early else "scorer_only")
    if early:
        entry["retained_ms"] = 300_000
    return entry


def scoring_row(capture):
    uid = capture["id"]
    return row(uid, "confirmation", research_role="D-adapt", adaptation_visibility="scorer_only",
               recorded_at=capture["start"], allowed_memory_cutoff=capture["allowed_memory_cutoff"],
               session_id=uid, session_id_basis=f"session-{uid}", recording_date_evidence=f"recording_date-{uid}",
               true_speaker_id=capture["speaker"], split_group_id=capture["group"], upstream_revision="v1",
               original_recording_id=uid, end_sample=4_800_000, duration_ms=300_000)


class CalibrationIntakeTests(unittest.TestCase):
    def test_manifest_binds_only_same_authorized_later_session(self):
        early = capture("earlier", "calibration")
        later = capture("later", "confirmation")
        target = scoring_row(later)
        with tempfile.TemporaryDirectory() as scratch:
            metadata = Path(scratch) / "intake.jsonl"
            manifest = Path(scratch) / "scorer.jsonl"

            def bind(candidate, budget_ms=180_000, expected_path=None):
                metadata.write_text("\n".join(map(json.dumps, [{"schema": SCHEMA}, early, later])), encoding="utf-8")
                manifest.write_text(json.dumps(candidate) + "\n", encoding="utf-8")
                return bind_confirmation(metadata, manifest, budget_ms, expected_path=expected_path)

            receipt = bind(target)
            self.assertEqual(receipt["confirmation_ids"], ["later"])
            self.assertEqual(receipt["candidate_calibration_ms"], 180_000)
            self.assertEqual(receipt["status"], "technical_metadata_only")
            expected = Path(scratch) / "expected.json"
            expected.write_text(json.dumps(receipt), encoding="utf-8")
            cli = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("pv_next_calibration_intake.py")),
                                  "--metadata", str(metadata), "--confirmation-manifest", str(manifest),
                                  "--budget-ms", "180000", "--expected-binding", str(expected)],
                                 check=True, capture_output=True, text=True)
            self.assertEqual(json.loads(cli.stdout), receipt)
            with self.assertRaisesRegex(ValueError, "differs from the expected frozen binding"):
                bind(dict(target, reference_sha256=sha("different references")), expected_path=expected)
            with self.assertRaisesRegex(ValueError, "differs from the expected frozen binding"):
                bind(target, budget_ms=300_000, expected_path=expected)
            for change, error in (
                ({"research_role": "D-core"}, "membership mismatch"),
                ({"audio_sha256": sha("substituted")}, "source identity mismatch"),
                ({"split_group_id": "new-group"}, "source identity mismatch"),
                ({"end_sample": 4_784_000, "duration_ms": 299_000}, "source window mismatch"),
                ({"adaptation_visibility": "none"}, "reference binding mismatch"),
            ):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, error):
                    bind(dict(target, **change))
            early["retained_ms"] = 179_999
            with self.assertRaisesRegex(ValueError, "missing eligible earlier calibration"):
                bind(target)

    def test_session_cannot_be_split_for_independent_group_count(self):
        a = capture("earlier-a", "calibration")
        b = capture("earlier-b", "calibration")
        b.update(speaker="other-speaker", group="other-group", session=a["session"])
        b["evidence"]["session"]["session"] = a["session"]
        payload = "\n".join(map(json.dumps, [{"schema": SCHEMA}, a, b])).encode()
        with self.assertRaisesRegex(ValueError, "split_source_dependency_group"):
            parse_metadata(payload)

    def test_non_target_source_bridge_cannot_be_dropped_before_clustering(self):
        early = capture("earlier", "calibration")
        later = capture("later", "confirmation")
        early_other = dict(capture("earlier-other", "calibration"), speaker="other", group="other-group")
        later_other = dict(capture("later-other", "confirmation"), speaker="other", group="other-group")
        targets = [scoring_row(later), dict(scoring_row(later_other), dialogue_pair_id="bridge-dialogue")]
        bridge = row("bridge", "confirmation", research_role="D-terms", session_id="later",
                     session_id_basis="session-later", dialogue_pair_id="bridge-dialogue")
        with tempfile.TemporaryDirectory() as scratch:
            metadata = Path(scratch) / "intake.jsonl"
            manifest = Path(scratch) / "scorer.jsonl"
            entries = [{"schema": SCHEMA}, early, later, early_other, later_other]
            metadata.write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
            manifest.write_text("\n".join(map(json.dumps, targets)), encoding="utf-8")
            self.assertEqual(bind_confirmation(metadata, manifest, 180_000)["connected_groups"], 2)
            manifest.write_text("\n".join(map(json.dumps, [*targets, bridge])), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "source component split across metadata groups"):
                bind_confirmation(metadata, manifest, 180_000)


if __name__ == "__main__":
    unittest.main()
