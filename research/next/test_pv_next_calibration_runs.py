"""Synthetic R06 controls for binding runs and independent wizard observations."""
import json
from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile
import unittest

from pv_next_calibration_intake import SCHEMA, bind_confirmation
from pv_next_calibration_runs import calibration_run_report
from pv_next_confirmation_blind import statement_bytes
from pv_next_decisions import decide, read_json
from pv_next_eval import RULES
from test_pv_next_calibration_intake import capture, scoring_row
from test_pv_next_eval import sha


def wizard_trial(case, environment, middle, duration):
    events = [("opened", 0), *middle, ("returned_to_normal", duration)]
    return dict(trial_id=case, case=case, environment=environment, source="observed_wizard",
                new_profile_applied=case in {"core_finish", "extended_auto_end"}, pending_calibration_jobs=0,
                events=[dict(event=kind, monotonic_ms=800000 + ms) for kind, ms in events])


class CalibrationRunTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        policy, _ = read_json(Path(__file__).parent / "configs" / "gates.json")
        policy["status"] = "frozen"
        self.gates = self.put("gates.json", policy)
        self.early = capture("earlier", "calibration")
        self.later = capture("later", "confirmation")
        metadata = self.jsonl("metadata.jsonl", [{"schema": SCHEMA}, self.early, self.later])
        manifest = self.jsonl("scorer.jsonl", [scoring_row(self.later)])
        cohort = self.put("binding.json", bind_confirmation(metadata, manifest, 180000))
        self.pcm = dict(sha256=sha("matched pcm"), format="f32le", rate=16000, channels=1, frames=4_800_000)
        input_manifest = self.jsonl("pcm.jsonl", [dict(utterance_id="later", audio_sha256=sha("later"), pcm=self.pcm)])
        self.environment = dict(pc_sha256=sha("pc"), apk_sha256=sha("apk"), model_bundle_sha256=sha("model"),
                                uncalibrated_settings_sha256=sha("base"), backend="backend", input_device_id="mic",
                                load_id="normal")
        settings = dict(primary_route="accuracy", budget_ms=180000, environment=self.environment,
                        custodian_id="fixture-steward", metadata=self.receipt(metadata),
                        confirmation_manifest=self.receipt(manifest), cohort_binding=self.receipt(cohort),
                        canonical_inputs=self.receipt(input_manifest), input_conversion_sha256=sha("conversion"))
        self.prereg = dict(schema_version=1, scope="D-adapt", normalization=RULES,
                          gates_sha256=self.receipt(self.gates)["sha256"], frozen_at="2026-01-01T00:00:00Z", g08=settings)
        self.evidence = dict(scope="D-adapt", schema_version=1, calibration={})
        self.evidence_path = self.root / "evidence.json"
        self.profile = dict(speaker_id="speaker", used_prefix=[["earlier", 180000]], created_at="2026-01-01T00:05:00Z",
                            snapshot=self.receipt(self.put("profile.json", {"test": "profile"})))
        self.samples = {}
        self.batch = None
        for arm in ("baseline", "candidate"):
            identity = dict(id=arm, configuration_sha256=sha(arm))
            self.prereg[arm] = identity.copy()
            self.evidence[arm] = dict(**identity, run_id=arm, kind="measured", environment=self.environment.copy(),
                                      operator_id="fixture-operator",
                                      started_at="2026-01-03T00:00:00Z", completed_at="2026-01-03T00:06:00Z",
                                      calibration_budget_ms=180000 if arm == "candidate" else 0,
                                      state_reset=dict(run_id=arm, source="observed_state_reset", profiles_cleared=True,
                                                       history_disabled=True, at="2026-01-02T23:59:45Z"))
            self.samples[arm] = dict(utterance_id="later", run_id=arm, audio_sha256=sha("later"),
                                     pre_adaptation_pcm=self.pcm.copy(), effective_backend="backend",
                                     active_profile_sha256=self.profile["snapshot"]["sha256"] if arm == "candidate" else None,
                                     input_at="2026-01-03T00:00:30Z", terminal_at="2026-01-03T00:00:31Z",
                                     terminal="text", raw_text_sha256=sha("measured text"))
        self.wizard = [
            wizard_trial("core_finish", self.environment, [("finish_available", 179000), ("finish_chosen", 179500)], 180000),
            wizard_trial("extended_auto_end", self.environment,
                         [("extension_chosen", 178000), ("finish_available", 179000), ("auto_end", 299500)], 300000),
            wizard_trial("skip", self.environment, [("skip_chosen", 1000)], 1100),
            wizard_trial("cancel", self.environment, [("cancel_chosen", 3000)], 3150),
        ]

    def put(self, filename, value):
        path = self.root / filename
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def jsonl(self, filename, records):
        path = self.root / filename
        path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        return path

    def receipt(self, path):
        return dict(path=path.name, sha256=sha256(path.read_bytes()).hexdigest())

    def report(self, trusted_signers=None):
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        record = self.evidence["calibration"]
        profiles = self.batch["profiles"] if self.batch else [self.profile]
        record["profiles"] = self.receipt(self.jsonl("profiles.jsonl", profiles))
        record["wizard"] = self.receipt(self.jsonl("wizard.jsonl", self.wizard))
        for arm, sample in self.samples.items():
            records = self.batch[arm] if self.batch else [sample]
            self.evidence[arm]["observations"] = self.receipt(self.jsonl(f"{arm}.jsonl", records))
        return calibration_run_report(self.gates, self.put(self.evidence_path.name, self.evidence),
                                      trusted_signers=trusted_signers, include_statement=True)

    def seal(self, pending):
        statement = self.root / "statement.json"
        statement.write_bytes(statement_bytes(pending["custody_statement"]))
        key, trust = self.root / "secret", self.root / "allowed"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        trust.write_text("fixture-steward " + key.with_suffix(".pub").read_text(encoding="utf-8"), encoding="utf-8")
        subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g08", "-f", str(key), str(statement)],
                       check=True, capture_output=True)
        self.evidence["calibration"]["custody_seal"] = dict(statement=self.receipt(statement),
                                                            signature=self.receipt(statement.with_suffix(".json.sig")))
        return trust

    def test_same_version_input_profile_and_budget_are_required(self):
        self.assertIsNone(self.report()["gate_decision"])
        self.evidence["candidate"]["environment"]["apk_sha256"] = sha("different apk")
        with self.assertRaisesRegex(ValueError, "frozen version"):
            self.report()
        self.evidence["candidate"]["environment"] = self.environment.copy()
        self.samples["candidate"]["pre_adaptation_pcm"]["sha256"] = sha("different pcm")
        self.samples["baseline"]["pre_adaptation_pcm"]["sha256"] = sha("different pcm")
        with self.assertRaisesRegex(ValueError, "frozen pre-adaptation PCM"):
            self.report()
        for sample in self.samples.values():
            sample["pre_adaptation_pcm"] = self.pcm.copy()
        self.samples["candidate"]["terminal"] = "no_text"
        with self.assertRaisesRegex(ValueError, "missing measured text"):
            self.report()
        self.samples["candidate"]["terminal"] = "text"
        self.samples["baseline"]["active_profile_sha256"] = self.profile["snapshot"]["sha256"]
        with self.assertRaisesRegex(ValueError, "applied profile differs"):
            self.report()
        self.samples["baseline"]["active_profile_sha256"] = None
        self.profile["used_prefix"] = [["later", 180000]]
        with self.assertRaisesRegex(ValueError, "authorized allocation"):
            self.report()
        self.profile["used_prefix"] = [["earlier", 180000]]
        self.evidence["candidate"]["calibration_budget_ms"] = 300000
        with self.assertRaisesRegex(ValueError, "budget differs"):
            self.report()

    def test_wizard_cannot_hide_foreground_waits_or_require_re_recording(self):
        self.wizard[1]["events"][-1]["monotonic_ms"] = 1100001
        with self.assertRaisesRegex(ValueError, "clock does not cover"):
            self.report()
        self.wizard[1]["events"][-1]["monotonic_ms"] = 1100000
        self.wizard[0]["events"].insert(1, dict(event="rerecord_request", monotonic_ms=801000))
        with self.assertRaisesRegex(ValueError, "rerecord request"):
            self.report()
        self.wizard[0]["events"].pop(1)
        self.wizard[-1]["pending_calibration_jobs"] = 1
        with self.assertRaisesRegex(ValueError, "left calibration running"):
            self.report()
        self.wizard[-1]["pending_calibration_jobs"] = 0
        self.wizard.pop()
        with self.assertRaisesRegex(ValueError, "Missing core finish"):
            self.report()

    def test_independent_seal_binds_the_records_but_does_not_decide_g08(self):
        pending = self.report()
        self.assertEqual(pending["status"], "pending_independent_custody")
        trust = self.seal(pending)
        result = self.report(trust)
        self.assertTrue(result["custody_seal_verified"])
        self.assertEqual(result["status"], "run_evidence_bound")
        self.assertIsNone(result["gate_decision"])
        self.wizard[-1]["events"][-1]["monotonic_ms"] = 803200
        with self.assertRaisesRegex(ValueError, "seal does not match"):
            self.report(trust)

    def test_both_routes_require_independent_run_operators(self):
        for route in ("accuracy", "latency"):
            self.prereg["g08"]["primary_route"] = route
            for arm in ("baseline", "candidate"):
                for operator in (None, " ", self.prereg["g08"]["custodian_id"]):
                    with self.subTest(route=route, arm=arm, operator=operator):
                        if operator is None:
                            del self.evidence[arm]["operator_id"]
                        else:
                            self.evidence[arm]["operator_id"] = operator
                        with self.assertRaisesRegex(ValueError, "independent of the identified run operators"):
                            self.report()
                        self.evidence[arm]["operator_id"] = "fixture-operator"

    def test_seal_binds_both_run_operators(self):
        pending = self.report()
        trust = self.seal(pending)
        for arm in ("baseline", "candidate"):
            with self.subTest(arm=arm):
                self.evidence[arm]["operator_id"] = "different-operator"
                with self.assertRaisesRegex(ValueError, "seal does not match"):
                    self.report(trust)
                self.evidence[arm]["operator_id"] = "fixture-operator"

    def test_gate_uses_acoustic_accuracy_only_after_custodian_seals_the_pair(self):
        from pv_next_targeted import ACOUSTIC

        self.batch = {"profiles": [], "baseline": [], "candidate": []}
        metadata, manifest, frozen_pcm = [{"schema": SCHEMA}], [], []
        outputs = {"baseline": [], "candidate": []}
        for i in range(30):
            early, later = capture(f"earlier-{i}", "calibration"), capture(f"later-{i}", "confirmation")
            for source in (early, later):
                source.update(speaker=f"speaker-{i}", group=f"group-{i}")
            uid = later["id"]
            metadata.extend((early, later))
            manifest.append(scoring_row(later))
            pcm = dict(self.pcm, sha256=sha(f"raw pcm {i}"))
            frozen_pcm.append(dict(utterance_id=uid, audio_sha256=sha(uid), pcm=pcm))
            self.batch["profiles"].append(dict(self.profile, speaker_id=later["speaker"],
                                               used_prefix=[[early["id"], 180000]]))
            for arm, text in (("baseline", "goodbye"), ("candidate", "\u4f60\u597d")):
                self.batch[arm].append(dict(self.samples[arm], utterance_id=uid, audio_sha256=sha(uid),
                                             pre_adaptation_pcm=pcm, raw_text_sha256=sha(text)))
                outputs[arm].append(dict(utterance_id=uid, run_id=arm, audio_sha256=sha(uid), raw_text=text))
        intake = self.jsonl("paired-intake.jsonl", metadata)
        manifest_path = self.jsonl("paired-scorer.jsonl", manifest)
        cohort = self.put("paired-binding.json", bind_confirmation(intake, manifest_path, 180000))
        self.prereg["g08"].update(metadata=self.receipt(intake), confirmation_manifest=self.receipt(manifest_path),
                                  cohort_binding=self.receipt(cohort),
                                  canonical_inputs=self.receipt(self.jsonl("paired-pcm.jsonl", frozen_pcm)),
                                  accuracy=dict(target=ACOUSTIC, utterance_ids=[row["utterance_id"] for row in manifest],
                                                acoustic_conditions=["synthetic"],
                                                min_clusters=30, min_baseline_errors=20, resamples=100,
                                                seed=22, reference_root="references"))
        self.evidence["calibration"]["accuracy"] = {
            arm: self.receipt(self.jsonl(f"raw-{arm}.jsonl", records)) for arm, records in outputs.items()}
        pending = self.report()
        self.assertIsNone(pending["gate_decision"])
        trust = self.seal(pending)
        refs = self.root / "references"
        refs.mkdir()
        for row in manifest:
            (refs / row["reference_text_path"]).write_bytes("\u4f60\u597d".encode("utf-8"))
        self.assertEqual(self.report(trust)["gate_decision"], "pass")
        gates = decide(self.gates, self.evidence_path, trusted_signers=trust)["gates"]
        self.assertEqual(next(gate for gate in gates if gate["id"] == "G08")["status"], "pass")
        self.evidence["disabled_features"] = {"G08": {}}
        with self.assertRaisesRegex(ValueError, "disabled-feature declaration"):
            self.report(trust)
        self.evidence["disabled_features"] = []
        with self.assertRaisesRegex(ValueError, "must be an object"):
            self.report(trust)


if __name__ == "__main__":
    unittest.main()
