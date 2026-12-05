"""Synthetic G04 evidence controls. Exposure is fixture metadata, with no real audio."""
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest

from pv_next_confirmation_blind import digest, statement_bytes
from pv_next_critical import COVERAGE, METHOD, bind_dadapt_quality_state, evaluate_critical, intersect, spans
from pv_next_decisions import decide
from pv_next_eval import RULES, utc_time, validate_manifest
from pv_next_stats import poisson_rate_lower_bound
from test_pv_next_eval import row, sha


class CriticalTests(unittest.TestCase):
    def test_poisson_lower_and_coverage_primitives(self):
        self.assertEqual(poisson_rate_lower_bound(0, 10), 0)
        self.assertAlmostEqual(poisson_rate_lower_bound(1, 10), -math.log(0.95) / 10)
        self.assertEqual(spans([[0, 2], [2, 4]], 6), [(0, 4)])
        self.assertEqual(intersect([(0, 5), (8, 12)], [(3, 10)]), [(3, 5), (8, 10)])
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            spans([[0, 3], [2, 4]], 6)

    def test_bound_scope_counts_custody_and_refusals(self):
        with tempfile.TemporaryDirectory() as work:
            self.run_confirmation(Path(work))

    def test_dadapt_quality_cannot_reuse_dcore_authorization(self):
        policy = json.loads((Path(__file__).parent / "configs/gates.json").read_text(encoding="utf-8"))
        gate = next(item for item in policy["gates"] if item["id"] == "G04")
        item = row("adapt", "confirmation", research_role="D-adapt")
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            rights = root / "rights.json"
            rights.write_text(json.dumps(dict(scope="G04 confirmation", custodian_id="fixture-steward",
                                              authorized_at="2025-12-31T00:00:00Z",
                                              critical_audio_sha256=[item["audio_sha256"]])), encoding="utf-8")
            prereg = dict(g04=dict(method=METHOD, poisson_assumption="independent_stationary_counts",
                                    harmful_grouping="pooled_B0_correct",
                                    rights=dict(path=rights.name, sha256=digest(rights))))
            with self.assertRaisesRegex(ValueError, "Critical audio authorization differs"):
                evaluate_critical(gate, policy, {}, root, {"trace": {}}, prereg, utc_time("2026-01-01T00:00:00Z"),
                                  {"adapt": item}, {}, cohort_scope="D-adapt")

    def test_g08_negative_probe_cannot_disable_the_measured_candidate_profile(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)

            def write(name, value):
                path = root / name
                path.write_text(json.dumps(value) + "\n", encoding="utf-8")
                return dict(path=name, sha256=digest(path))

            profiles = dict(baseline=None, candidate=sha("active profile"))
            evidence = {}
            for arm in profiles:
                captured = dict(utterance_id="negative", effective_backend="backend", active_configuration_sha256=sha(arm),
                                active_profile_sha256=None)
                fixtures = dict(configuration_sha256=sha(arm), effective_backend="backend", active_profile_sha256=profiles[arm],
                                observed_at="2026-01-02T01:00:00Z")
                evidence[arm] = dict(operator_id=f"operator-{arm}", environment={"backend": "backend"},
                                     configuration_sha256=sha(arm), started_at="2026-01-02T00:00:00Z",
                                     completed_at="2026-01-02T02:00:00Z",
                                     negative_capture_sources=dict(sender_monitor=write(f"{arm}-sender.jsonl", captured)),
                                     fixture_results=write(f"{arm}-fixtures.json", fixtures))
            with self.assertRaisesRegex(ValueError, "negative exposure used a different"):
                bind_dadapt_quality_state(evidence, root, {"negative": {}}, "fixture-steward", profiles)

    def run_confirmation(self, root):
        def write(name, value, *, jsonl=False):
            path = root / name
            content = "".join(json.dumps(v) + "\n" for v in value) if jsonl else json.dumps(value)
            path.write_text(content, encoding="utf-8")
            return dict(path=name, sha256=digest(path))

        config = Path(__file__).parent / "configs/gates.json"
        policy = json.loads(config.read_text(encoding="utf-8"))
        policy["status"] = "frozen"
        gate = next(item for item in policy["gates"] if item["id"] == "G04")
        gate["false_publication"]["B0_noninferiority_margin"] = 0.1
        gates = write("gates.json", policy)
        data = [row(f"fixture-{i}", "confirmation", research_role="D-core",
                    language_tags=[["zh"], ["en"], ["zh", "en"]][i % 3]) for i in range(5000)]
        _, split_hash = validate_manifest(data)
        length = 60 * 3600 * 16000
        negative_rows = [row(f"negative-fixture-{i}", "confirmation", research_role="D-negative",
                             end_sample=length, duration_ms=60 * 3600 * 1000) for i in range(2)]
        categories = gate["critical_subsets"]["separate_scoring_opportunities"]
        opportunities = [dict(opportunity_id=f"{item['utterance_id']}:{category}",
                              utterance_id=item["utterance_id"], audio_sha256=item["audio_sha256"],
                              category=category, span=[0, 160]) for item in data for category in categories]
        fixtures = {sha(category): category for category in gate["deterministic_regressions"]["fixtures"]}
        rights = dict(scope="G04 confirmation", custodian_id="synthetic-custodian",
                      authorized_at="2025-12-31T00:00:00Z",
                      critical_audio_sha256=[item["audio_sha256"] for item in data],
                      negative_audio_sha256=[item["audio_sha256"] for item in negative_rows])
        prereg = dict(schema_version=1, scope="D-core", gates_sha256=gates["sha256"], split_hash=split_hash,
                      normalization=RULES, frozen_at="2026-01-01T00:00:00Z",
                      g04=dict(method=METHOD, poisson_assumption="independent_stationary_counts",
                               harmful_grouping="pooled_B0_correct",
                               opportunities=write("opportunities.jsonl", opportunities, jsonl=True),
                               negative_manifest=write("negative.jsonl", negative_rows, jsonl=True),
                               rights=write("rights.json", rights), fixtures=write("fixtures.json", fixtures)))
        evidence = dict(schema_version=1, scope="D-core", critical={}, manifest=write("manifest.jsonl", data, jsonl=True))
        observed = {}

        def write_observations(arm, preserve_raw=False):
            run = evidence[arm]
            windows = observed[arm]
            run["negative_observations"] = write(arm + "-negative.jsonl", windows, jsonl=True)
            if preserve_raw:
                return
            captures = {}
            for channel in sorted(COVERAGE):
                entries = []
                for window in windows:
                    record = {field: window[field] for field in ("utterance_id", "audio_sha256", "opened_at", "drained_at")}
                    record.update(channel=channel, run_id=run["run_id"], configuration_sha256=run["configuration_sha256"],
                                  intervals=window["coverage"][channel])
                    if channel == "sender_monitor":
                        record["send_events"] = window["send_events"]
                    entries.append(record)
                captures[channel] = write(f"{arm}-{channel}.jsonl", entries, jsonl=True)
            run["negative_capture_sources"] = captures

        for arm, arm_id in (("baseline", "B0"), ("candidate", "C1")):
            binding = dict(id=arm_id, configuration_sha256=sha(arm_id))
            prereg[arm] = binding
            run_id = arm_id + "-fixture"
            text = [dict(utterance_id=item["utterance_id"], audio_sha256=item["audio_sha256"],
                         outcome="published", published_text=arm_id + item["utterance_id"]) for item in data]
            if arm == "candidate":
                text[0].update(outcome="not_published", published_text="")
            publication = write(arm + "-publication.jsonl", text, jsonl=True)
            ratings = [dict(opportunity_id=item["opportunity_id"], correct=not (
                arm == "baseline" and item["utterance_id"] == "fixture-1"),
                publication_sha256=publication["sha256"],
                opportunities_sha256=prereg["g04"]["opportunities"]["sha256"]) for item in opportunities]
            durations = [("2026-01-02T00:00:00Z", "2026-01-04T12:00:00Z"),
                         ("2026-01-04T12:00:00Z", "2026-01-07T00:00:00Z")]
            observed[arm] = [dict(utterance_id=row["utterance_id"], audio_sha256=row["audio_sha256"],
                                  opened_at=began, drained_at=ended,
                                  coverage={key: [[0, length]] for key in COVERAGE}, send_events=[])
                             for row, (began, ended) in zip(negative_rows, durations, strict=True)]
            send = dict(event_id="send-1", publication_id="publication-1", kind="text", success=True,
                        nonempty_text=True, source_span=[0, 160], sent_at="2026-01-02T00:00:01Z")
            observed[arm][0]["send_events"] = [send, dict(send)]
            if arm == "candidate":
                observed[arm][0]["send_events"].extend((dict(send, event_id="send-2"),
                                                       dict(send, success=False, event_id="failed-attempt")))
            control = dict(run_id=run_id, configuration_sha256=binding["configuration_sha256"], publication_id="control")
            sent_control = write(arm + "-control-send.json", dict(
                **control, success=True, nonempty_text=True, sent_at="2026-01-08T00:00:01Z", text_sha256=sha("control")))
            displayed_control = write(arm + "-control-display.json", dict(
                **control, surface="VRChat", nonempty_display_observed=True, observed_at="2026-01-08T00:00:02Z",
                rendered_text_sha256=sha("control")))
            evidence[arm] = dict(**binding, run_id=run_id, kind="measured",
                                 started_at="2026-01-01T23:59:00Z", completed_at="2026-01-09T00:00:00Z",
                                 publication_source="observed_display", final_publication=publication,
                                 critical_rating_source="blinded_semantic_adjudication",
                                 critical_ratings=write(arm + "-ratings.jsonl", ratings, jsonl=True),
                                 non_target_mode="measured_live_production",
                                 positive_control=write(arm + "-control.json", dict(
                                     **control, send_evidence=sent_control, display_evidence=displayed_control)),
                                 fixture_results=write(arm + "-fixtures.json", dict(
                                     run_id=run_id, violated=dict.fromkeys(fixtures, False))))
            write_observations(arm)

        def decision(*, trust=None, include_statement=False):
            evidence["preregistration"] = write("prereg.json", prereg)
            report = decide(root / "gates.json", root / write("evidence.json", evidence)["path"],
                            trusted_signers=trust, include_custody_statement=include_statement)
            self.assertIsNone(report["release_claim"])
            return next(item for item in report["gates"] if item["id"] == "G04")

        pending = decision(include_statement=True)
        self.assertEqual(pending["status"], "undetermined")
        totals = pending["measurement"]["critical"]["numbers/units"]
        self.assertEqual((totals["opportunities"], totals["broken"], totals["fixed"]), (5000, 1, 1))
        self.assertEqual(totals["baseline_correct"], 4999)
        self.assertEqual(pending["measurement"]["pooled_harm"]["baseline_correct"], 4999 * 4)
        result = pending["measurement"]["non_target"]
        self.assertEqual(result["hours"], 120)
        self.assertEqual([result["arms"][arm]["sends"] for arm in ("baseline", "candidate")], [1, 2])
        self.assertEqual(result["absolute_status"], "pass")

        statement = root / "custody.json"
        statement.write_bytes(statement_bytes(pending["custody_statement"]))
        key = root / "test-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g04", "-f", str(key), str(statement)],
                       check=True, capture_output=True)
        allowed = root / "allowed-signers"
        allowed.write_text("synthetic-custodian " + (root / "test-key.pub").read_text(), encoding="utf-8")
        evidence["critical"]["custody_seal"] = {
            "statement": dict(path=statement.name, sha256=digest(statement)),
            "signature": dict(path="custody.json.sig", sha256=digest(root / "custody.json.sig")),
        }
        trusted = decision(trust=allowed)
        self.assertEqual(trusted["status"], "pass", trusted)
        self.assertTrue(trusted["measurement"]["custody_seal_verified"])

        evidence["candidate"]["non_target_mode"] = "headless_engineering"
        self.assertIn("development or offline", decision()["missing"][0])
        evidence["candidate"]["non_target_mode"] = "measured_live_production"
        capture = evidence["candidate"]["negative_capture_sources"].pop("receiver_monitor")
        self.assertIn("all four coverage", decision()["missing"][0])
        evidence["candidate"]["negative_capture_sources"]["receiver_monitor"] = capture
        sends = observed["candidate"][0].pop("send_events")
        observed["candidate"][0]["send_events"] = []
        write_observations("candidate", preserve_raw=True)
        self.assertIn("differ from original sender ledger", decision()["missing"][0])
        observed["candidate"][0]["send_events"] = sends
        conflicted = dict(observed["candidate"][0]["send_events"][0], success=False)
        observed["candidate"][0]["send_events"].append(conflicted)
        write_observations("candidate")
        self.assertIn("Conflicting records", decision()["missing"][0])
        observed["candidate"][0]["send_events"].pop()
        write_observations("candidate")
        observed["baseline"][0]["coverage"]["receiver_monitor"] = [[160, length]]
        write_observations("baseline", preserve_raw=True)
        self.assertIn("differs from original monitor", decision()["missing"][0])
        write_observations("baseline")
        partial = decision()
        self.assertEqual(partial["measurement"]["non_target"]["arms"]["candidate"]["uncovered_sends"], 2)
        self.assertEqual(partial["measurement"]["non_target"]["absolute_status"], "undetermined")
        self.assertIn("does not match", decision(trust=allowed)["missing"][0])
        observed["baseline"][0]["coverage"]["receiver_monitor"] = [[0, length]]
        write_observations("baseline")

        opportunities.append(dict(opportunities[0], opportunity_id="duplicate-anchor"))
        prereg["g04"]["opportunities"] = write("opportunities.jsonl", opportunities, jsonl=True)
        self.assertIn("Duplicate critical", decision()["missing"][0])
        opportunities.pop()
        prereg["g04"]["opportunities"] = write("opportunities.jsonl", opportunities, jsonl=True)
        changed_fixture = dict.fromkeys(fixtures, False)
        changed_fixture[next(iter(fixtures))] = True
        evidence["candidate"]["fixture_results"] = write(
            "candidate-fixtures.json", dict(run_id="C1-fixture", violated=changed_fixture))
        failed = decision(include_statement=True)
        self.assertEqual(failed["measurement"]["deterministic"]["new_violations"], 1)
        failed_statement = root / "failed-custody.json"
        failed_statement.write_bytes(statement_bytes(failed["custody_statement"]))
        subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g04", "-f", str(key),
                        str(failed_statement)], check=True, capture_output=True)
        evidence["critical"]["custody_seal"] = {
            "statement": dict(path=failed_statement.name, sha256=digest(failed_statement)),
            "signature": dict(path="failed-custody.json.sig", sha256=digest(root / "failed-custody.json.sig")),
        }
        self.assertEqual(decision(trust=allowed)["status"], "fail")
        gate["false_publication"]["B0_noninferiority_margin"] = None
        prereg["gates_sha256"] = write("gates.json", policy)["sha256"]
        self.assertIn("frozen B0 noninferiority margin", decision()["missing"][0])


if __name__ == "__main__":
    unittest.main()
