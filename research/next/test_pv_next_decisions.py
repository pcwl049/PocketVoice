"""Synthetic controls: no live runs, downloads or recordings."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pv_next_decisions as decisions
from pv_next_eval import RULES, validate_manifest
from test_pv_next_eval import row, sha


class DecisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.real_gates = Path(__file__).parent / "configs" / "gates.json"
        policy, _ = decisions.read_json(self.real_gates)
        self.policy = policy
        self.policy["status"] = "frozen"
        self.gates = self.put("gates.json", policy)
        self.evidence = {"schema_version": 1, "scope": "D-core"}
        self.ref_rows = [
            ("z", ["zh"], "\u732b"),
            ("e", ["en"], "hello"),
            ("m", ["zh", "en"], "\u732b hello"),
        ]
        rows = [row(uid, "confirmation", research_role="D-core", language_tags=tags,
                    reference_sha256=sha(raw)) for uid, tags, raw in self.ref_rows]
        _, digest = validate_manifest(rows)
        self.evidence["manifest"] = self.receipt(self.jsonl("manifest.jsonl", rows))
        self.evidence["reference_root"] = "."
        self.prereg = {"schema_version": 1, "scope": "D-core",
                       "frozen_at": "2026-01-01T00:00:00Z",
                       "gates_sha256": self.receipt(self.gates)["sha256"],
                       "split_hash": digest, "normalization": RULES,
                       "min_clusters": 3, "resamples": 200, "seed": 8}
        for uid, _, raw in self.ref_rows:
            (self.root / f"{uid}.txt").write_text(raw, encoding="utf-8")
        for arm, arm_id in (("baseline", "B0"), ("candidate", "C1")):
            binding = {"id": arm_id, "configuration_sha256": sha(arm_id)}
            self.prereg[arm] = binding
            self.evidence[arm] = {**binding, "run_id": f"{arm_id}-1", "kind": "measured",
                                  "started_at": "2026-01-02T00:00:00Z"}
            self.predictions(arm, {})

    def put(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")
        return path

    def jsonl(self, name, values):
        path = self.root / name
        path.write_text("".join(json.dumps(v) + "\n" for v in values), encoding="utf-8")
        return path

    def receipt(self, path):
        return {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def predictions(self, arm, substitutions):
        pred = self.jsonl(f"{arm}.jsonl", [
            {"utterance_id": uid, "raw_text": substitutions.get(uid, raw),
             "audio_sha256": sha(uid)} for uid, _, raw in self.ref_rows
        ])
        self.evidence[arm]["predictions"] = self.receipt(pred)

    def report(self, policy=None):
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        return decisions.decide(policy or self.gates, self.put("evidence.json", self.evidence))

    def g02(self, report):
        self.assertIsNone(report["release_claim"])
        return next(row for row in report["gates"] if row["id"] == "G02")

    def test_proposal_and_development_remain_pending(self):
        self.assertEqual(self.g02(self.report(self.real_gates))["status"], "undetermined")
        self.evidence["scope"] = "D-dev"
        pending = self.g02(self.report())
        self.assertIn("development", pending["missing"][0])
        self.assertNotIn("measurement", pending)

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_pass_fail_and_crossing_from_paired_raw(self, _cohort):
        result = self.g02(self.report())
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["measurement"]["high"], 0)
        self.assertEqual(result["measurement"]["n_clusters"], 3)
        self.assertEqual(result["trace"]["baseline"]["run_id"], "B0-1")
        self.predictions("candidate", {"e": ""})
        self.assertEqual(self.g02(self.report())["status"], "undetermined")
        self.predictions("candidate", {"e": "", "z": "", "m": ""})
        self.assertEqual(self.g02(self.report())["status"], "fail")

    def test_undersized_core_cannot_qualify(self):
        result = self.g02(self.report())
        self.assertEqual(result["status"], "undetermined")
        self.assertIn("at least 1000 original source segments", result["missing"][0])
        self.assertNotIn("measurement", result)

    def test_canonical_speaker_floor_and_overlapping_windows(self):
        rows = {str(i): row(str(i), true_speaker_id=f"speaker-{i % 29}") for i in range(1000)}
        with self.assertRaisesRegex(ValueError, "at least 30 canonical speakers"):
            decisions.validate_core_cohort(rows)
        rows["0"]["true_speaker_id"] = "speaker-extra"
        self.assertEqual(decisions.validate_core_cohort(rows)["canonical_speakers"], 30)
        rows["0"]["parent_recording_id"] = rows["1"]["parent_recording_id"] = "same-recording"
        rows["0"]["sample_rate"] = 8000
        rows["0"]["end_sample"] = 8000
        with self.assertRaisesRegex(ValueError, "overlaps"):
            decisions.validate_core_cohort(rows)
        rows["0"]["parent_recording_id"] = rows["1"]["original_recording_id"]
        rows["1"]["parent_recording_id"] = None
        with self.assertRaisesRegex(ValueError, "overlaps"):
            decisions.validate_core_cohort(rows)
        rows["0"]["parent_recording_id"] = "intermediate-ancestor"
        rows["2"]["original_recording_id"] = "intermediate-ancestor"
        rows["2"]["parent_recording_id"] = rows["1"]["original_recording_id"]
        rows["2"]["start_sample"], rows["2"]["end_sample"] = 16000, 32000
        with self.assertRaisesRegex(ValueError, "overlaps"):
            decisions.validate_core_cohort(rows)

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_configuration_drift_tamper_and_pre_freeze(self, _cohort):
        self.evidence["candidate"]["configuration_sha256"] = sha("other")
        self.assertIn("configuration differs", self.g02(self.report())["missing"][0])
        self.evidence["candidate"]["configuration_sha256"] = sha("C1")
        self.evidence["candidate"]["started_at"] = "2025-01-01T00:00:00Z"
        self.assertIn("does not follow", self.g02(self.report())["missing"][0])
        self.evidence["candidate"]["started_at"] = "2026-01-02T00:00:00Z"
        (self.root / "candidate.jsonl").write_text("bad", encoding="utf-8")
        self.assertIn("SHA-256 mismatch", self.g02(self.report())["missing"][0])

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_unsupported_metric_and_inadequate_clusters_remain_pending(self, _cohort):
        self.policy["gates"][1]["metric"] = "candidate minus B0 WER"
        self.put("gates.json", self.policy)
        self.assertIn("metric domain", self.g02(self.report())["missing"][0])
        self.policy["gates"][1]["metric"] = "candidate minus B0 MER"
        self.put("gates.json", self.policy)
        self.prereg["min_clusters"] = 4
        self.assertIn("independent clusters", self.g02(self.report())["missing"][0])

    def test_only_matching_scoped_disabled_receipt_is_not_applicable(self):
        verification = {"gate_id": "G08", "scope": "D-core", "candidate_id": "C1",
                        "configuration_sha256": sha("C1"), "enabled": False}
        self.evidence["disabled_features"] = {
            "G08": self.receipt(self.put("disabled.json", verification)),
            "G04": self.receipt(self.put("wrong.json", {**verification, "gate_id": "G04"})),
            "G09": self.receipt(self.put("scope.json", {**verification, "gate_id": "G09", "scope": "D-dev"})),
        }
        gates = {g["id"]: g["status"] for g in self.report()["gates"]}
        self.assertEqual(gates["G08"], "not_applicable")
        self.assertEqual(gates["G09"], "undetermined")
        self.assertEqual(gates["G04"], "undetermined")

    def test_exact_boundary_and_transitive_cluster(self):
        self.assertEqual(decisions.classify(-0.1, 0.2, 0.2), "pass")
        self.assertEqual(decisions.classify(0.2, 0.4, 0.2), "undetermined")
        a = row("a", true_speaker_id=["speaker-a", "speaker-b"])
        b = row("b", true_speaker_id="speaker-b", session_id="x")
        c = row("c", session_id="x")
        self.assertEqual(len(set(decisions.clusters(dict(a=a, b=b, c=c)).values())), 1)


if __name__ == "__main__":
    unittest.main()
