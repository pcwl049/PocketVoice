"""Synthetic controls: no live runs, downloads or recordings."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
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

    def report(self, policy=None, **kwargs):
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        return decisions.decide(policy or self.gates, self.put("evidence.json", self.evidence), **kwargs)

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
    def test_unsigned_g02_does_not_open_dcore_references(self, _cohort):
        with patch.object(decisions, "score", side_effect=AssertionError("read D-core before custody verification")):
            result = self.g02(self.report())
        self.assertEqual(result["status"], "undetermined")
        self.assertNotIn("measurement", result)
        self.assertIn("independent custody", result["missing"][0])
        self.assertEqual(result["trace"]["baseline"]["run_id"], "B0-1")

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_g02_signed_runs_and_prediction_replacement(self, _cohort):
        from pv_next_confirmation_blind import statement_bytes
        from pv_next_quality import main as export_quality_statement

        rights = {"scope": "G02 confirmation", "custodian_id": "fixture-steward",
                  "authorized_at": "2025-12-31T00:00:00Z", "audio_sha256": [sha(uid) for uid, *_ in self.ref_rows]}
        artifacts = {arm: {key: sha(f"{arm}-{key}") for key in ("pc_sha256", "android_sha256", "model_archive_sha256")}
                     for arm in ("baseline", "candidate")}
        self.prereg["g02"] = dict(rights=self.receipt(self.put("quality-rights.json", rights)), artifacts=artifacts)
        for arm, assets in artifacts.items():
            self.evidence[arm].update(quality_artifacts=assets.copy(), operator_id="fixture-operator",
                                      completed_at="2026-01-02T00:01:00Z")
        record = self.evidence["quality"] = {}
        key, trust = self.root / "quality-key", self.root / "quality-trust"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        trust.write_text("fixture-steward " + key.with_suffix(".pub").read_text(encoding="utf-8"),
                         encoding="utf-8")

        def seal(name):
            with patch.object(decisions, "score", side_effect=AssertionError("read D-core when generating statement")):
                gate = self.g02(self.report(include_custody_statement=True))
                self.assertEqual(gate["status"], "undetermined")
                path = self.root / name
                with patch.object(sys, "argv", ["pv_next_quality", "--gates", str(self.gates),
                                                "--evidence", str(self.root / "evidence.json"), "--out", str(path)]):
                    export_quality_statement()
            self.assertEqual(path.read_bytes(), statement_bytes(gate["custody_statement"]))
            subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g02", "-f", str(key), str(path)],
                           check=True, capture_output=True)
            record["custody_seal"] = dict(statement=self.receipt(path), signature=self.receipt(Path(str(path) + ".sig")))

        seal("matching")
        passed = self.g02(self.report(trusted_signers=trust))
        self.assertEqual(passed["status"], "pass")
        self.assertTrue(passed["measurement"]["custody_seal_verified"])
        self.assertEqual(passed["measurement"]["high"], 0)
        self.assertEqual(passed["measurement"]["n_clusters"], 3)
        self.predictions("candidate", {"e": ""})
        with patch.object(decisions, "score", side_effect=AssertionError("read D-core with a stale signature")):
            stale_seal = self.g02(self.report(trusted_signers=trust))
        self.assertIn("does not match", stale_seal["missing"][0])
        self.assertEqual(stale_seal["status"], "undetermined")
        seal("crossing")
        crossing = self.g02(self.report(trusted_signers=trust))
        self.assertEqual(crossing["status"], "undetermined")
        self.assertTrue(crossing["measurement"]["custody_seal_verified"])
        self.predictions("candidate", {"e": "", "z": "", "m": ""})
        seal("failed")
        self.assertEqual(self.g02(self.report(trusted_signers=trust))["status"], "fail")
        self.evidence["candidate"]["quality_artifacts"]["pc_sha256"] = sha("different-pc")
        swapped = self.g02(self.report(trusted_signers=trust))
        self.assertIn("runtime assets differ", swapped["missing"][0])
        self.assertEqual(swapped["status"], "undetermined")

    def test_undersized_core_cannot_qualify(self):
        result = self.g02(self.report())
        self.assertEqual(result["status"], "undetermined")
        self.assertIn("at least 1000 original source segments", result["missing"][0])
        self.assertNotIn("measurement", result)

    def test_historical_aishell_test_cannot_qualify_as_dcore(self):
        for source in ({"dataset_name": "aishell_1"}, {"dataset_name": "AISHELL-1"},
                       {"archive_name": "data_aishell.tgz"}):
            historical = row("old", "confirmation", research_role="D-core", source_split="test", **source)
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "Historical AISHELL-1 test is excluded"):
                decisions.validate_core_cohort({"old": historical})

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_operation_needs_observation_and_seal_and_counts_mandatory_actions(self, _cohort):
        from pv_next_confirmation_blind import statement_bytes

        def find(report, identifier):
            return next(gate for gate in report["gates"] if gate["id"] == identifier)

        identities = dict(pc_sha256=sha("pc"), android_sha256=sha("apk"))
        cases = {"utterance_ids": ["z", "e"]}
        self.prereg["g06"] = dict(**identities, custodian_id="fixture-steward",
                                  cases=self.receipt(self.put("cases.json", cases)))
        for arm in ("baseline", "candidate"):
            self.evidence[arm].update(completed_at="2026-01-02T00:05:00Z", publication_source="observed_display",
                                      final_publication=self.receipt(self.jsonl(f"display-{arm}.jsonl", [
                                          dict(utterance_id=uid, audio_sha256=sha(uid), outcome="published",
                                               published_text=raw) for uid, _, raw in self.ref_rows
                                      ])))
        run = {key: self.evidence["candidate"][key] for key in ("run_id", "configuration_sha256")}
        context = dict(**run, **identities, startup="ordinary_pc_android", input="physical_microphone",
                       display_surface="VRChat", operator_id="operator", observer_id="observer",
                       calibration_seconds=0, personal_history_enabled=False)
        rows = [dict(**run, utterance_id=uid, audio_sha256=sha(uid), outcome="published", actions=[])
                for uid in cases["utterance_ids"]]
        rows[0]["actions"] = [dict(kind="correction", required=False)]
        record = self.evidence["operation"] = dict(context=self.receipt(self.put("context.json", context)))
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))

        def report(signers=None):
            record["observations"] = self.receipt(self.jsonl("operation.jsonl", rows))
            return decisions.decide(self.gates, self.put("evidence.json", self.evidence),
                                    trusted_signers=signers, include_custody_statement=True)

        pending = find(report(), "G06")
        self.assertEqual(pending["status"], "undetermined")
        self.assertEqual(pending["measurement"]["mandatory"]["correction"], 0)
        self.assertEqual(pending["measurement"]["optional"]["correction"], 1)
        missing = rows.pop()
        self.assertIn("cover every frozen case", find(report(), "G06")["missing"][0])
        rows.append(missing)
        rows[0]["outcome"] = "not_published"
        self.assertIn("differs from the actual display", find(report(), "G06")["missing"][0])
        rows[0]["outcome"] = "published"

        key, trust = self.root / "steward", self.root / "allowed"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        trust.write_text("fixture-steward " + key.with_suffix(".pub").read_text(encoding="utf-8"),
                         encoding="utf-8")

        def seal(label):
            path = self.root / label
            path.write_bytes(statement_bytes(find(report(), "G06")["custody_statement"]))
            subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g06", "-f", str(key), str(path)],
                           check=True, capture_output=True)
            record["custody_seal"] = dict(statement=self.receipt(path),
                                           signature=self.receipt(Path(str(path) + ".sig")))

        seal("pass")
        passed = report(trust)
        self.assertEqual(find(passed, "G06")["status"], "pass")
        self.assertEqual(find(passed, "G01")["status"], "undetermined")
        rows[0]["actions"][0]["required"] = True
        self.assertEqual(find(report(trust), "G06")["status"], "undetermined")
        seal("fail")
        failed = report(trust)
        self.assertEqual(find(failed, "G06")["status"], "fail")
        self.assertEqual(find(failed, "G01")["status"], "fail")

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_targeted_routes_bind_frozen_inputs_and_signatures(self, _cohort):
        from pv_next_confirmation_blind import statement_bytes
        from pv_next_targeted import ACOUSTIC, METHOD, TERMINOLOGY

        ids = [uid for uid, _, _ in self.ref_rows]
        rights = self.put("target-rights.json", dict(
            scope="G07 confirmation", custodian_id="fixture-steward", authorized_at=self.prereg["frozen_at"],
            audio_sha256=[sha(uid) for uid in ids]))
        settings = self.prereg["g07"] = dict(target=ACOUSTIC, method=METHOD, min_baseline_errors=3,
                                            utterance_ids=ids, rights=self.receipt(rights))
        self.predictions("baseline", dict.fromkeys(ids, ""))
        for arm in ("baseline", "candidate"):
            self.evidence[arm]["targeted_predictions"] = self.evidence[arm]["predictions"].copy()
        record = self.evidence["targeted"] = {}

        def report(signers=None):
            self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
            result = decisions.decide(self.gates, self.put("evidence.json", self.evidence),
                                      trusted_signers=signers, include_custody_statement=True)
            return next(gate for gate in result["gates"] if gate["id"] == "G07")

        def seal(label):
            statement = self.root / label
            statement.write_bytes(statement_bytes(report()["custody_statement"]))
            subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g07", "-f", str(key), str(statement)],
                           check=True, capture_output=True)
            record["custody_seal"] = dict(statement=self.receipt(statement),
                                           signature=self.receipt(statement.with_suffix(".sig")))

        unsigned = report()
        self.assertEqual(unsigned["status"], "undetermined")
        self.assertEqual(unsigned["measurement"]["relative_error_reduction"], 1)
        self.assertTrue(unsigned["measurement"]["below_recommended_screening_floor"])
        key, trust = self.root / "target-steward", self.root / "target-allowed"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        trust.write_text("fixture-steward " + key.with_suffix(".pub").read_text(encoding="utf-8"), encoding="utf-8")
        seal("acoustic")
        self.assertEqual(report(trust)["status"], "pass")
        settings["utterance_ids"] = ["unknown"]
        self.assertIn("distinct frozen D-core", report(trust)["missing"][0])
        settings["utterance_ids"] = ids

        settings["target"] = TERMINOLOGY
        opportunities = [dict(utterance_id=uid, audio_sha256=sha(uid), opportunity_id=uid,
                              category="entities", span=[0, 1]) for uid in ids]
        settings["opportunities"] = self.receipt(self.jsonl("entity-opportunities.jsonl", opportunities))
        for arm in ("baseline", "candidate"):
            run = self.evidence[arm]
            run.update(completed_at="2026-01-02T00:05:00Z", publication_source="observed_display",
                       critical_rating_source="blinded_semantic_adjudication")
            run["targeted_publication"] = self.receipt(self.jsonl(f"entity-display-{arm}.jsonl", [
                dict(utterance_id=uid, audio_sha256=sha(uid), outcome="published", published_text=raw)
                for uid, _, raw in self.ref_rows]))
            run["targeted_ratings"] = self.receipt(self.jsonl(f"entity-ratings-{arm}.jsonl", [
                dict(opportunity_id=uid, correct=arm == "candidate",
                     publication_sha256=run["targeted_publication"]["sha256"],
                     opportunities_sha256=settings["opportunities"]["sha256"]) for uid in ids]))

        self.assertIn("seal does not match", report(trust)["missing"][0])
        seal("terminology")
        qualified = report(trust)
        self.assertEqual(qualified["status"], "pass")
        self.assertEqual(qualified["measurement"]["metric"], "entity opportunity error rate")
        self.assertEqual(qualified["measurement"]["baseline_errors"], 3)
        (self.root / "entity-ratings-candidate.jsonl").write_text("", encoding="utf-8")
        self.assertIn("SHA-256 mismatch", report(trust)["missing"][0])

    def test_targeted_point_interval_and_sample_requirements(self):
        from pv_next_targeted import targeted_measurement

        def decide_cells(cells, min_baseline_errors=10):
            return targeted_measurement(dict(zip("zem", cells)), self.prereg, 0.95, 0.2, 50,
                                        min_baseline_errors)

        self.assertEqual(decide_cells([(10, 8, 20)] * 3)[0], "pass")
        self.assertEqual(decide_cells([(10, 9, 20)] * 3)[0], "fail")
        self.assertEqual(decide_cells([(10, 0, 20), (10, 9, 20), (10, 11, 20)])[0], "undetermined")
        self.assertEqual(decide_cells([(10, 0, 20)] * 3, min_baseline_errors=31)[0], "undetermined")
        self.assertIsNone(decide_cells([(0, 0, 20)] * 3)[2]["relative_error_reduction"])
        with self.assertRaisesRegex(ValueError, "at least 3 independent clusters"):
            decide_cells([(10, 0, 20)] * 2)

    def test_zero_calibration_requires_all_same_report_dependencies(self):
        indexed = {f"G{i:02}": {"status": "pass"} for i in range(2, 7)}
        assets = dict(pc_sha256=sha("pc"), android_sha256=sha("apk"))
        indexed["G02"].update(measurement=dict(custody_seal_verified=True),
                              trace=dict(candidate=dict(runtime_assets=assets.copy())))
        indexed["G06"].update(measurement=dict(custody_seal_verified=True, calibration_seconds=0,
                                               personal_history_enabled=False),
                              trace=dict(operation_context_sha256=sha("context"), runtime_artifacts=assets.copy()))
        result = dict(status="undetermined", missing=[], trace={})
        decisions.decide_zero_calibration(self.policy, indexed, result)
        self.assertEqual(result["status"], "pass")
        for key in assets:
            indexed["G06"]["trace"]["runtime_artifacts"] = dict(assets, **{key: sha("different artifact")})
            result = dict(status="undetermined", missing=[], trace={})
            decisions.decide_zero_calibration(self.policy, indexed, result)
            self.assertEqual(result["status"], "undetermined")
            self.assertIn("same candidate PC and APK", result["missing"][0])
        indexed["G06"]["trace"]["runtime_artifacts"] = assets.copy()
        indexed["G06"]["measurement"]["personal_history_enabled"] = True
        decisions.decide_zero_calibration(self.policy, indexed, result)
        self.assertEqual(result["status"], "fail")

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_recovery_rejects_emulator_missing_case_and_lost_state(self, _cohort):
        from pv_next_confirmation_blind import statement_bytes

        start = {f"{key}_sha256": sha(key) for key in ("pc", "android", "android_signer", "model_manifest")}
        start.update(configuration_sha256=self.evidence["candidate"]["configuration_sha256"],
                     effective_backend="htp")
        automatic = ("timeout", "crash", "fails qualification")
        cpu = dict(start, effective_backend="cpu", configuration_sha256=sha("cpu"))
        targets = {case: cpu for case in automatic}
        targets.update({"generic mode": cpu, "previous version": dict(start, android_sha256=sha("previous APK"))})
        state = self.receipt(self.put("retained.json", dict(
            private_app_marker_sha256=sha("private"), local_model_marker_sha256=sha("model"))))
        self.prereg["g12"] = dict(candidate=start, targets=targets, device_id="fixture-device",
                                  custodian_id="fixture-steward", retained_state=state)
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        rows = [dict(case=case, run_id=self.evidence["candidate"]["run_id"], device_kind="physical_arm64",
                     device_id="fixture-device", entrypoint="ordinary_pc_android", observed_at="2026-01-02T00:00:00Z",
                     operator_id="operator", observer_id="observer", before=start, after=target,
                     automatic=case in automatic, generic_mode=case == "generic mode",
                     retained_before_sha256=state["sha256"], retained_after_sha256=state["sha256"],
                     observation_capture=self.receipt(self.put(f"{case}.capture", {"case": case})),
                     recovery_probe=dict(observation_id=case, audio_sha256=sha("source"),
                                         rendered_text_sha256=sha("result"), outcome="published",
                                         input="physical_microphone", surface="VRChat"))
                for case, target in targets.items()]
        recovery = self.evidence["recovery"] = {}

        def gate(signers=None):
            recovery["observations"] = self.receipt(self.jsonl("recovery.jsonl", rows))
            report = decisions.decide(self.gates, self.put("evidence.json", self.evidence),
                                      trusted_signers=signers, include_custody_statement=True)
            self.assertIsNone(report["release_claim"])
            return next(result for result in report["gates"] if result["id"] == "G12")

        self.assertEqual(gate()["status"], "undetermined")
        rows[0]["device_kind"] = "x86_64_emulator"
        self.assertIn("physical ARM64", gate()["missing"][0])
        rows[0]["device_kind"] = "physical_arm64"
        absent = rows.pop()
        self.assertIn("every frozen recovery case", gate()["missing"][0])
        rows.append(absent)
        captured = rows[1]["observation_capture"]
        rows[1]["observation_capture"] = rows[0]["observation_capture"]
        self.assertIn("separate original observation captures", gate()["missing"][0])
        rows[1]["observation_capture"] = captured
        key, trust = self.root / "recovery-key", self.root / "recovery-trust"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        trust.write_text("fixture-steward " + key.with_suffix(".pub").read_text(encoding="utf-8"),
                         encoding="utf-8")

        def seal(name):
            path = self.root / name
            path.write_bytes(statement_bytes(gate()["custody_statement"]))
            subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g12", "-f", str(key), str(path)],
                           check=True, capture_output=True)
            recovery["custody_seal"] = dict(statement=self.receipt(path),
                                             signature=self.receipt(Path(str(path) + ".sig")))

        seal("valid-recovery")
        self.assertEqual(gate(trust)["status"], "pass")
        absent["retained_after_sha256"] = sha("lost state")
        self.assertEqual(gate(trust)["status"], "undetermined")
        rows[0]["automatic"] = False
        rows[1]["recovery_probe"].update(outcome="not_published", rendered_text_sha256=None)
        seal("failed-recovery")
        failed = gate(trust)
        self.assertEqual(failed["status"], "fail")
        outcomes = failed["measurement"]["recovery_cases"]
        self.assertEqual(outcomes["timeout"]["failures"], ["wrong recovery control"])
        self.assertEqual(outcomes["crash"]["failures"], ["no visible publication after recovery"])
        self.assertEqual(outcomes["previous version"]["failures"], ["retained state changed"])

        self.prereg["g12"]["capture_method"] = "separate-recovery-captures-v1"
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        rows[0]["automatic"] = True
        rows[1]["recovery_probe"].update(outcome="published", rendered_text_sha256=sha("result"))
        absent["retained_after_sha256"] = state["sha256"]
        displays = {}
        for row in rows:
            case = row["case"]
            trace_file = self.receipt(self.put(f"{case}.trace", {"fixture_transition": case}))
            operator = {name: row[name] for name in ("case", "run_id", "device_id", "operator_id", "entrypoint",
                                                     "before", "after", "automatic", "generic_mode", "observed_at")}
            operator.update(retained_before=state, retained_after=state, transition_trace=trace_file)
            row["observation_capture"] = self.receipt(self.put(f"{case}.operator.json", operator))
            probe = row["recovery_probe"]
            display = {name: row[name] for name in ("case", "run_id", "device_id", "observer_id", "observed_at")}
            display.update(probe, operator_capture_sha256=row["observation_capture"]["sha256"],
                           raw_capture=self.receipt(self.put(f"{case}.display", {"fixture_display": case})))
            displays[case] = display
            probe["display_observation"] = self.receipt(self.put(f"{case}.display.json", display))
        seal("separate-recovery-captures")
        self.assertEqual(gate(trust)["status"], "pass")

        first, second = rows[:2]
        first_probe, second_probe = first["recovery_probe"], second["recovery_probe"]
        old_capture = second_probe["display_observation"]
        second_probe["display_observation"] = first_probe["display_observation"]
        self.assertIn("differs from its recovery case", gate(trust)["missing"][0])
        second_probe["display_observation"] = old_capture
        display = displays[second["case"]]
        display["raw_capture"] = displays[first["case"]]["raw_capture"]
        second_probe["display_observation"] = self.receipt(self.put("copied.display.json", display))
        self.assertIn("distinct nonempty original", gate(trust)["missing"][0])

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_stability_seals_actual_sends_and_counts_boundary_violations(self, _cohort):
        from pv_next_confirmation_blind import statement_bytes

        def packet(request, fragment, ns, text="same"):
            body = text.encode() + b"\0"
            data = b"/chatbox/input\0\0,sTF\0\0\0\0" + body + bytes(-len(body) % 4)
            return dict(request_id=request, fragment_id=fragment, ns=ns, udp_payload_hex=data.hex(),
                        packet_sha256=hashlib.sha256(data).hexdigest())

        cases = {"cancel-case": "cancel", "reconnect-case": "reconnect", "switch-case": "profile switch"}
        assets = dict(pc_sha256=sha("PC"), android_sha256=sha("APK"))
        self.prereg["g10"] = dict(**assets, cases=self.receipt(self.put("cases.json", cases)),
                                  custodian_id="fixture-steward", profile_switch=["auto", "standard"])
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        run = {key: self.evidence["candidate"][key] for key in ("run_id", "configuration_sha256")}
        rows = [dict(**run, **assets, case=case, event=event, operator_id="operator", opened_ns=0, boundary_ns=10,
                     connection_before=1, connection_after=2 if event == "reconnect" else 1,
                     profiles=["auto", "standard"] if event == "profile switch" else ["auto", "auto"],
                     retired_reply_ns=11, closed_ns=30, retired_request="old", recovered_request="fresh",
                     commits=[dict(request_id="old", ns=1, text="same"),
                              dict(request_id="fresh", ns=12, text="same")],
                     sent=[packet("old", "1", 2), packet("fresh", "1", 13)])
                for case, event in cases.items()]
        # A final-only path can retire an unresolved request without any committed text.
        rows[2]["commits"].pop(0)
        rows[2]["sent"].pop(0)
        record = self.evidence["stability"] = {}
        originals = [self.receipt(self.put(f"{case}.capture", {"case": case})) for case in cases]

        def gate(signers=None, *, drop_receiver=False):
            received = [dict(**run, case=row["case"], observer_id="receiver", complete=True, raw_capture=capture,
                             packets=[dict(sha256=p["packet_sha256"], bytes=len(bytes.fromhex(p["udp_payload_hex"])))
                                      for p in row["sent"]]) for row, capture in zip(rows, originals, strict=True)]
            if drop_receiver:
                received[0]["packets"].pop()
            record.update(sender_observations=self.receipt(self.jsonl("sender.jsonl", rows)),
                          receiver_observations=self.receipt(self.jsonl("receiver.jsonl", received)))
            report = decisions.decide(self.gates, self.put("evidence.json", self.evidence),
                                      trusted_signers=signers, include_custody_statement=True)
            return next(gate for gate in report["gates"] if gate["id"] == "G10")

        self.assertIn("differs from the actual sender", gate(drop_receiver=True)["missing"][0])
        rows[1]["connection_after"] = rows[1]["connection_before"]
        self.assertIn("new connection", gate()["missing"][0])
        rows[1]["connection_after"] = 2
        rows[2]["profiles"] = ["auto", "auto"]
        self.assertIn("frozen switch", gate()["missing"][0])
        rows[2]["profiles"] = ["auto", "standard"]
        unsigned = gate()
        self.assertEqual(unsigned["status"], "undetermined")
        self.assertEqual(unsigned["measurement"]["totals"]["duplicate_sends"], 0)
        key, trust = self.root / "stability-key", self.root / "stability-trust"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        trust.write_text("fixture-steward " + key.with_suffix(".pub").read_text(encoding="utf-8"),
                         encoding="utf-8")

        def seal(name):
            path = self.root / name
            path.write_bytes(statement_bytes(gate()["custody_statement"]))
            subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g10", "-f", str(key), str(path)],
                           check=True, capture_output=True)
            record["custody_seal"] = dict(statement=self.receipt(path),
                                          signature=self.receipt(Path(str(path) + ".sig")))

        seal("stable")
        self.assertEqual(gate(trust)["status"], "pass")
        rows[0]["commits"].insert(1, dict(request_id="old", ns=9, text="rewrite"))
        rows[0]["sent"].append(packet("old", "2", 15, "late"))
        rows[1]["sent"].append(packet("fresh", "2", 15))
        self.assertEqual(gate(trust)["status"], "undetermined")
        seal("unstable")
        rejected = gate(trust)
        self.assertEqual(rejected["status"], "fail")
        self.assertEqual(rejected["measurement"]["totals"],
                         dict(prefix_rewrites=1, late_sends=1, duplicate_sends=1))

    @patch.object(decisions, "validate_core_cohort", return_value={})
    def test_bounded_run_needs_continuous_sampling_and_queue_terminals(self, _cohort):
        from pv_next_bounded import METRICS, NANOSECONDS
        from pv_next_confirmation_blind import statement_bytes

        policy = next(rule for rule in self.policy["gates"] if rule["id"] == "G11")
        policy["required_explicit_caps"] = {k: dict.fromkeys(v, 100) for k, v in METRICS.items()}
        self.put("gates.json", self.policy)
        self.prereg["gates_sha256"] = self.receipt(self.gates)["sha256"]
        assets = dict(pc_sha256=sha("PC"), android_sha256=sha("APK"))
        self.prereg["g11"] = dict(**assets, mode="ordinary", custodian_id="fixture-steward", device_id="onyx-fixture",
                                  minimum_voice_duty_ppm=700_000, maximum_playback_drift_ppm=1000,
                                  minimum_segment_mix_ppm=dict(short=250_000, medium=250_000, long=350_000),
                                  maximum_sample_gap_ns=60 * NANOSECONDS, overload_queue="pc_text_fragments",
                                  overload_capacity_units=16)
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        run = {key: self.evidence["candidate"][key] for key in ("run_id", "configuration_sha256")}
        identity = dict(pc_instance="fixture-pc-start", android_instance="fixture-android-start")
        context = dict(**run, **assets, **identity, device_kind="physical_arm64", device_id="onyx-fixture",
                       entrypoint="ordinary_pc_android", operator_id="operator", opened_ns=0,
                       closed_ns=1800 * NANOSECONDS)
        workload = [dict(start_ns=i * 60 * NANOSECONDS, end_ns=(i + 1) * 60 * NANOSECONDS,
                         played_samples=960000, voiced_samples=672000,
                         segment_samples=dict(short=200000, medium=200000, long=272000)) for i in range(30)]
        samples = [dict(**identity, ns=i * 60 * NANOSECONDS, android_foreground_service=True,
                        measurements={key: dict.fromkeys(values, 50 if key == "memory" else 0)
                                      for key, values in METRICS.items()}) for i in range(31)]
        queues = [dict(queue=queue, id=queue, event="admitted", amount=1, ns=1)
                  for queue in sorted(METRICS["queues"])]
        queues.extend(dict(row, event="completed", ns=2) for row in queues.copy())
        overload = dict(**run, **assets, device_id=context["device_id"], queue="pc_text_fragments",
                        capacity_units=16, offered_units=20, rejected_units=4, deferred_units=0,
                        recovered=True, pending_at_close=dict.fromkeys(METRICS["queues"], 0))
        record = self.evidence["resources"] = dict(context=self.receipt(self.put("resources.json", context)),
                                                   workload=self.receipt(self.jsonl("workload.jsonl", workload)))

        def gate(signers=None):
            if "replay_input" not in self.prereg["g11"]:
                record["workload"] = self.receipt(self.jsonl("workload.jsonl", workload))
            if "queue_clock" not in self.prereg["g11"]:
                record["queue_events"] = self.receipt(self.jsonl("queues.jsonl", queues))
            record.update(samples=self.receipt(self.jsonl("samples.jsonl", samples)),
                          overload=self.receipt(self.put("overload.json", overload)))
            report = decisions.decide(self.gates, self.put("evidence.json", self.evidence),
                                      trusted_signers=signers, include_custody_statement=True)
            return next(item for item in report["gates"] if item["id"] == "G11")

        self.assertEqual(gate()["status"], "undetermined")
        observed_mix = [row["segment_samples"] for row in workload]
        for row in workload:
            row["segment_samples"] = dict(short=672000, medium=0, long=0)
        self.assertIn("duration mix", gate()["missing"][0])
        for row, segment_counts in zip(workload, observed_mix, strict=True):
            row["segment_samples"] = segment_counts
        missing = samples.pop(1)
        self.assertIn("unmeasured interval", gate()["missing"][0])
        samples.insert(1, missing)
        item = queues.pop()
        self.assertIn("terminal queue balance", gate()["missing"][0])
        queues.append(item)

        key, trust = self.root / "bounded-key", self.root / "bounded-trust"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        trust.write_text("fixture-steward " + key.with_suffix(".pub").read_text(encoding="utf-8"),
                         encoding="utf-8")

        def seal(name):
            path = self.root / name
            path.write_bytes(statement_bytes(gate()["custody_statement"]))
            subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g11", "-f", str(key), str(path)],
                           check=True, capture_output=True)
            record["custody_seal"] = dict(statement=self.receipt(path),
                                          signature=self.receipt(Path(str(path) + ".sig")))

        seal("bounded")
        self.assertEqual(gate(trust)["status"], "pass")
        samples[-1]["measurements"]["memory"]["pc_peak_working_set_bytes"] = 101
        queues.extend([dict(queue="pc_text_fragments", id="late", event="admitted", amount=1, ns=3),
                       dict(queue="pc_text_fragments", id="late", event="expired", ns=7 * NANOSECONDS)])
        overload["recovered"] = False
        self.assertEqual(gate(trust)["status"], "undetermined")
        seal("exceeded")
        rejected = gate(trust)
        self.assertEqual(rejected["status"], "fail")
        self.assertCountEqual(rejected["measurement"]["violations"],
                              ["memory.pc_peak_working_set_bytes", "pc_text_fragments.age",
                               "overload_backpressure_or_recovery"])

        # Exercise the signed replay-derived path with synthetic one-hour timestamps and samples.
        total = 57_600_000
        model = sha("offline model bundle")
        wav = sha("recorded hour fixture")
        context.update(closed_ns=3602 * NANOSECONDS, model_archive_sha256=model)
        record["context"] = self.receipt(self.put("resources.json", context))
        record.pop("workload")
        record.pop("custody_seal")
        queues[-2:] = []
        overload["recovered"] = True
        samples[:] = [dict(samples[0], ns=i * NANOSECONDS) for i in (*range(0, 3601, 60), 3602)]
        sources = []
        for kind, start, end in (("short", 0, 17_280_000), ("medium", 17_280_000, 34_560_000),
                                 ("long", 34_560_000, total)):
            sources.append(dict(kind=kind, start_sample=start, end_sample=end, pause_after_samples=0,
                                rttm_marked_spans=[[start, end]]))
        timeline = self.receipt(self.put("replay-timeline.json", dict(rate=16000, total_samples=total, blocks=sources)))
        binding = self.receipt(self.put("replay-binding.json", dict(
            planned_samples=total, sample_rate=16000,
            artifacts=dict(pc={"sha256": assets["pc_sha256"]}, candidate_apk={"sha256": assets["android_sha256"]},
                           model_archive={"sha256": model}),
            inputs=dict(wav={"sha256": wav}, timeline={"sha256": timeline["sha256"]}),
        )))
        self.prereg["g11"].update(mode="continuous", replay_input=dict(binding=binding, timeline=timeline,
                                                                   maximum_preroll_ns=NANOSECONDS,
                                                                   maximum_drain_ns=NANOSECONDS))
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        brackets = dict(type="replay_resource", pc_working_set_bytes=45, pc_peak_working_set_bytes=55)
        replay = [
            dict(type="header", schema_version=3, input="realtime_wav", content_hashes=1, target_rate=16000,
                 qpc_frequency_hz=NANOSECONDS, audio_provenance=0),
            dict(type="replay_source", samples=total, wav_sha256=wav),
            dict(brackets, phase="opening", qpc_before=1, qpc_after=2),
            *[dict(type="replay_progress", samples=i * 480_000, qpc_ticks=(1 + i * 30) * NANOSECONDS)
              for i in range(121)],
            dict(brackets, phase="closing", qpc_before=3602 * NANOSECONDS - 1, qpc_after=3602 * NANOSECONDS),
            dict(type="end", capture_ok=1),
        ]
        record["replay_audit"] = dict(**run, pc_instance=identity["pc_instance"],
                                      log=self.receipt(self.jsonl("runtime-replay.jsonl", replay)))
        self.assertEqual(gate()["status"], "undetermined")
        seal("bounded-replay")
        verified = gate(trust)
        self.assertEqual(verified["status"], "pass")
        self.assertEqual(verified["measurement"]["workload"]["played_samples"], total)
        self.assertEqual(verified["measurement"]["resource_peaks"]["memory"]["pc_peak_working_set_bytes"], 55)
        replay[-2]["pc_peak_working_set_bytes"] = 110
        record["replay_audit"]["log"] = self.receipt(self.jsonl("runtime-replay.jsonl", replay))
        self.assertEqual(gate(trust)["status"], "undetermined")
        seal("fixture-high-replay-memory")
        self.assertEqual(gate(trust)["measurement"]["violations"], ["memory.pc_peak_working_set_bytes"])
        self.assertEqual(gate(trust)["status"], "fail")

        from test_pv_next_android_queue import event, log
        from test_pv_next_pc_queues import audio, text
        from test_pv_next_queue_clock import probe

        # Same signed replay path now derives all three queues from its raw captures.
        record.pop("queue_events")
        context.update(android_pid=42, android_boot_id="fixture-boot")
        record["context"] = self.receipt(self.put("resources.json", context))
        self.prereg["g11"]["queue_clock"] = dict(maximum_relative_skew_ppb=1,
                                                maximum_anchor_gap_ns=6 * NANOSECONDS,
                                                maximum_event_width_ns=300)
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        replay[-2]["pc_peak_working_set_bytes"] = 55
        start = 2 * NANOSECONDS
        packet = "1" * 64
        replay[4:4] = [
            audio(start, "connection_opened"), audio(start + 1000, "queued", 1, 80),
            audio(start + 2000, "expired", 1, 80), audio(start + 3000, "connection_closed"),
            dict(text(start + 1000, "planned", 1), packet_sha256=packet),
            text(start + 2000, "admitted", 1), text(start + 3000, "expired", 1),
        ]
        pc_log = self.receipt(self.jsonl("runtime-replay.jsonl", replay))
        record["replay_audit"]["log"] = pc_log
        anchor = start - 1000
        clock = dict(pc_clock="QueryPerformanceCounter()",
                     android_clock="libc++ steady_clock bracketed by CLOCK_MONOTONIC",
                     boot_id=context["android_boot_id"], endpoint="10.144.0.2:5555", device="onyx",
                     temporary_probe_removed=True,
                     batches=[[probe(1, anchor, 100, 200), probe(2, anchor + 6 * NANOSECONDS, 100, 200)]])
        audit = record["queue_clock_audit"] = dict(
            **run, **identity, android_pid=context["android_pid"], android_boot_id=context["android_boot_id"],
            android_run_us=100, pc_log=pc_log, clock=self.receipt(self.put("clock.json", clock)),
        )
        for adjust, status in ((-1000, "pass"), (0, "undetermined"), (1000, "fail")):
            raw = [log("PV_QUEUE_BEGIN run_us=100 capacity=1"),
                   event(1, 1, "enqueued", 1, tick=start),
                   event(2, 1, "dequeued", 0, tick=start + 4 * NANOSECONDS + adjust),
                   log("PV_QUEUE_END run_us=100 events=2 pending=0")]
            file = self.root / "android-queue.log"
            file.write_text("\n".join(raw) + "\n", encoding="utf-8")
            audit["android_log"] = self.receipt(file)
            seal(f"bounded-clock-{status}")
            report = gate(trust)
            self.assertEqual(report["status"], status)
            self.assertTrue(report["measurement"]["custody_seal_verified"])
            if status == "undetermined":
                self.assertIn("android_audio_jobs.age crosses the frozen limit", report["missing"])

        from io import StringIO
        from test_pv_next_android_resources import AndroidResourceTests

        # The same frozen-hour fixture can bind raw PC/Android memory and timed FGS snapshots.
        file.write_text("\n".join(raw[:2] + [event(2, 1, "dequeued", 0, tick=start + NANOSECONDS), raw[-1]]) + "\n",
                        encoding="utf-8")
        audit["android_log"] = self.receipt(file)
        policy["required_explicit_caps"]["memory"].update(android_peak_rss_bytes=300_000, android_pss_bytes=150_000)
        self.prereg["g11"]["resource_capture"] = "raw-process-brackets-v1"
        self.put("gates.json", self.policy)
        self.prereg["gates_sha256"] = self.receipt(self.gates)["sha256"]
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        template = AndroidResourceTests().capture(StringIO())
        template[0]["installed_apk_sha256"] = assets["android_sha256"]
        template[0].update(pid=17, boot_id="39f8dc1f-05a5-4422-8e3d-c7bd4512a669")
        context.update(android_pid=17, android_boot_id=template[0]["boot_id"], android_uid=template[0]["uid"],
                       android_process_start_ticks=template[0]["process_start_ticks"],
                       pc_pid=91, pc_creation_filetime=123)
        clock["boot_id"] = context["android_boot_id"]
        audit.update(android_pid=17, android_boot_id=context["android_boot_id"],
                     clock=self.receipt(self.put("clock.json", clock)))
        # Use the same PID in the raw queue capture as the Android resource records.
        file.write_text(file.read_text(encoding="utf-8").replace(" 42 59 I ", " 17 59 I "), encoding="utf-8")
        audit["android_log"] = self.receipt(file)
        record["context"] = self.receipt(self.put("resources.json", context))
        for row in samples:
            row["measurements"] = {name: values for name, values in row["measurements"].items() if name != "memory"}
            row.pop("android_foreground_service")
        ticks = [1000, *range(30 * NANOSECONDS, 3601 * NANOSECONDS, 30 * NANOSECONDS), 3601 * NANOSECONDS + 1000]
        android_rows = [template[0], template[1]]
        for seq, tick in enumerate(ticks, start=1):
            android_rows.extend([dict(template[2], sample_sequence=seq, pc_before_ns=tick, pc_after_ns=tick + 1),
                                 dict(template[3], sample_sequence=seq, pc_before_ns=tick + 2, pc_after_ns=tick + 3)])
        android_rows.extend([dict(template[-2], pc_before_ns=ticks[-1] + 4, pc_after_ns=ticks[-1] + 5),
                             dict(template[-1], samples=len(ticks), observed_ns=ticks[-1] + 6)])
        pc_rows = [dict(type="header", clock="windows_qpc_ns", file_sha256_at_attach=assets["pc_sha256"],
                        pid=91, creation_filetime=123),
                   *[dict(type="sample", pc_before_ns=tick, pc_after_ns=tick + 1, pc_working_set_bytes=40,
                          pc_peak_working_set_bytes=80) for tick in ticks[:-1]],
                   dict(type="process_exit", samples=len(ticks) - 1, observed_ns=3602 * NANOSECONDS + 1)]
        record["resource_audit"] = dict(**run, **identity,
                                        pc_log=self.receipt(self.jsonl("pc-memory.jsonl", pc_rows)),
                                        android_log=self.receipt(self.jsonl("android-memory.jsonl", android_rows)))
        seal("bounded-raw-resources")
        report = gate(trust)
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["measurement"]["resource_peaks"]["memory"]["pc_peak_working_set_bytes"], 80)
        self.assertEqual(report["measurement"]["raw_resource_observations"]["android_memory_observations"], len(ticks))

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
        from pv_next_confirmation_blind import statement_bytes

        artifacts = dict(pc_sha256=sha("PC"), android_sha256=sha("APK"), model_archive_sha256=sha("model"))
        inventory = self.receipt(self.put("candidate-inventory.json", dict(
            pc={"sha256": artifacts["pc_sha256"]}, candidate_apk={"sha256": artifacts["android_sha256"]},
            model_archive={"sha256": artifacts["model_archive_sha256"]},
        )))
        self.prereg["optional_features"] = {gate: dict(custodian_id="fixture-steward", inventory=inventory, **artifacts)
                                          for gate in ("G08", "G09")}
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        verification = dict(scope="D-core", candidate_id="C1", configuration_sha256=sha("C1"),
                            enabled=False, operator_id="fixture-operator", **artifacts)
        self.evidence["candidate"]["completed_at"] = "2026-01-02T00:01:00Z"
        runtime = self.receipt(self.put("runtime-readback.json", {"fixture": "ordinary observed controls"}))
        declarations = self.evidence["disabled_features"] = {}
        for gate, controls in (("G08", dict(calibration_enabled=False)),
                               ("G09", dict(automatic_learning_enabled=False, concurrent_auxiliary_compute_enabled=False))):
            observation = dict(verification, gate_id=gate, schema_version=1, entrypoint="ordinary_pc_android",
                               checked_at="2026-01-02T00:00:01Z", controls=controls, runtime_readback=runtime,
                               run_id="C1-1", pc_instance="fixture-pc", android_instance="fixture-android",
                               android_boot_id="fixture-boot", device_id="fixture-device")
            observation.pop("enabled")
            observed = self.receipt(self.put(f"{gate}-readback.json", observation))
            declarations[gate] = dict(self.receipt(self.put(
                f"{gate}.json", dict(verification, gate_id=gate, observations_sha256=observed["sha256"])
            )), observations=observed)

        def gates(signers=None):
            report = decisions.decide(self.gates, self.put("evidence.json", self.evidence),
                                      trusted_signers=signers, include_custody_statement=True)
            self.assertIsNone(report["release_claim"])
            return {gate["id"]: gate for gate in report["gates"]}

        key, trust = self.root / "disabled-key", self.root / "disabled-trust"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        trust.write_text("fixture-steward " + key.with_suffix(".pub").read_text(encoding="utf-8"), encoding="utf-8")
        draft = gates()
        self.assertEqual(draft["G08"]["status"], "undetermined")
        self.assertEqual(draft["G09"]["status"], "undetermined")
        exported = self.root / "disabled-g09-to-review.json"
        command = Path(__file__).with_name("pv_next_optional_feature.py")
        subprocess.run([sys.executable, "-B", str(command), "--gates", str(self.gates),
                        "--evidence", str(self.root / "evidence.json"), "--gate", "G09", "--out", str(exported)],
                       check=True, capture_output=True)
        self.assertEqual(exported.read_bytes(), statement_bytes(draft["G09"]["custody_statement"]))
        for gate, declaration in declarations.items():
            statement = self.root / f"{gate}-statement.json"
            statement.write_bytes(statement_bytes(draft[gate]["custody_statement"]))
            subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-optional-feature", "-f",
                            str(key), str(statement)], check=True, capture_output=True)
            declaration["custody_seal"] = dict(statement=self.receipt(statement),
                                               signature=self.receipt(statement.with_suffix(".json.sig")))
        declarations["G04"] = declarations["G08"]
        signed = gates(trust)
        self.assertEqual(signed["G08"]["status"], "not_applicable")
        self.assertEqual(signed["G09"]["status"], "not_applicable")
        self.assertEqual(signed["G04"]["status"], "undetermined")

        for change, error in ((dict(scope="D-dev"), "exact candidate"),
                              (dict(operator_id="fixture-steward"), "independent reviewer"),
                              (dict(checked="after-signing"), "exact candidate"),
                              (dict(android_sha256=sha("different APK")), "exact candidate")):
            with self.subTest(change=change):
                updated = dict(verification, gate_id="G09", observations_sha256=observed["sha256"], **change)
                declarations["G09"].update(self.receipt(self.put("changed.json", updated)))
                failed = gates(trust)["G09"]
                self.assertEqual(failed["status"], "undetermined")
                self.assertIn(error, failed["missing"][0])
        replacement = self.receipt(self.put("later-readback.json", dict(observation, checked_at="2026-01-02T00:00:02Z")))
        declarations["G09"].update(self.receipt(self.put("later-G09.json", dict(
            verification, gate_id="G09", observations_sha256=replacement["sha256"]))), observations=replacement)
        self.assertIn("Custody seal does not match", gates(trust)["G09"]["missing"][0])
        for change in (dict(controls=dict(automatic_learning_enabled=False, concurrent_auxiliary_compute_enabled=True)),
                       dict(enabled=True), dict(run_id="older-run"), dict(checked_at="2026-01-02T00:01:01Z")):
            with self.subTest(observation_change=change):
                changed = self.receipt(self.put("changed-readback.json", dict(observation, **change)))
                declarations["G09"].update(self.receipt(self.put("changed-G09.json", dict(
                    verification, gate_id="G09", observations_sha256=changed["sha256"]))), observations=changed)
                self.assertIn("optional controls were disabled", gates(trust)["G09"]["missing"][0])
        self.prereg["g06"] = dict(pc_sha256=sha("other PC"), android_sha256=artifacts["android_sha256"])
        self.evidence["preregistration"] = self.receipt(self.put("prereg.json", self.prereg))
        self.assertIn("different artifacts", gates(trust)["G08"]["missing"][0])

    def test_exact_boundary_and_transitive_cluster(self):
        self.assertEqual(decisions.classify(-0.1, 0.2, 0.2), "pass")
        self.assertEqual(decisions.classify(0.2, 0.4, 0.2), "undetermined")
        a = row("a", true_speaker_id=["speaker-a", "speaker-b"])
        b = row("b", true_speaker_id="speaker-b", session_id="x")
        c = row("c", session_id="x")
        self.assertEqual(len(set(decisions.clusters(dict(a=a, b=b, c=c)).values())), 1)


if __name__ == "__main__":
    unittest.main()
