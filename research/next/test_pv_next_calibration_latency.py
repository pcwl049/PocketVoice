from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from pv_next_calibration_latency import INPUT_KIND, TIMING_SOURCES, latency_spec, score_latency
from pv_next_decisions import final_publications, read_json
from pv_next_eval import utc_time
from pv_next_response import METHOD
from test_pv_next_eval import sha


class CalibrationLatencyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.policy, _ = read_json(Path(__file__).parent / "configs" / "gates.json")
        self.g08 = next(gate for gate in self.policy["gates"] if gate["id"] == "G08")
        self.ids = [f"clip-{i}" for i in range(3)]
        self.settings = dict(method=METHOD, utterance_ids=self.ids, min_clusters=3, resamples=100, seed=17,
                             min_timing_speakers=3, max_clock_drift_ppm=0, max_anchor_width_ns=0,
                             max_wall_clock_alignment_ns=0, reference_root="refs")
        refs = self.root / "refs"
        refs.mkdir()
        self.targets, self.groups, self.inputs, self.cases = {}, {}, {}, []
        self.observed = {"baseline": {}, "candidate": {}}
        self.publications = {"baseline": {}, "candidate": {}}
        self.timings = {"baseline": [], "candidate": []}
        self.predictions = {"baseline": [], "candidate": []}
        self.evidence = {arm: dict(operator_id="operator", configuration_sha256=sha(arm)) for arm in self.observed}
        self.critical = dict(status="pass", missing=[], measurement={"custody_seal_verified": True})
        for uid in self.ids:
            ref = f"{uid}.txt"
            (refs / ref).write_text("hello", encoding="utf-8")
            self.targets[uid] = dict(audio_sha256=sha(uid), reference_text_path=ref, reference_sha256=sha("hello"))
            self.groups[uid] = dict(group=uid, speaker=uid)
            pcm = dict(sha256=sha("pcm " + uid), rate=16000, frames=16000, channels=1, format="f32le")
            self.inputs[uid] = {"pcm": pcm}
            self.cases.append(dict(utterance_id=uid, audio_sha256=sha(uid), last_speech_frames=[8000, 8000],
                                   annotator_id="boundary-annotator"))
            for arm in self.observed:
                identity = dict(run_id=arm, audio_sha256=sha(uid))
                opened_at = "2026-01-03T00:00:30Z"
                terminal_at = "2026-01-03T00:00:31.450Z" if arm == "baseline" else "2026-01-03T00:00:31.050Z"
                committed_at = "2026-01-03T00:00:31.500Z" if arm == "baseline" else "2026-01-03T00:00:31.100Z"
                publication_id = f"{arm}:{uid}"
                self.observed[arm][uid] = dict(**identity, terminal="text", raw_text_sha256=sha("hello"),
                                                input_at=opened_at, terminal_at=terminal_at, pre_adaptation_pcm=pcm)
                self.publications[arm][uid] = dict(publication_id=publication_id, published_text="hello", outcome="published",
                                                   observed_at="2026-01-03T00:00:32Z")
                self.predictions[arm].append(dict(**identity, utterance_id=uid, raw_text="hello"))
                commit_ns = 1_500_000_000 if arm == "baseline" else 1_100_000_000
                self.timings[arm].append(dict(**identity, utterance_id=uid, configuration_sha256=sha(arm),
                                              connection_epoch=arm, request_id=uid,
                                              capture=dict(input_kind=INPUT_KIND, annotation="human_verified_speech",
                                                           continuous=True, run_id=arm, recorded_pcm_sha256=pcm["sha256"],
                                                           opened_at=opened_at,
                                                           sample_rate=16000, pc_clock_id=arm, last_speech_frames=[8000, 8000],
                                                           anchors=[dict(frame=0, timestamp_valid=True, pc_qpc_ns=[0, 0]),
                                                                    dict(frame=16000, timestamp_valid=True,
                                                                         pc_qpc_ns=[1_000_000_000, 1_000_000_000])]),
                                              stable_commit=dict(source="observed_final_stable_text", pc_clock_id=arm, run_id=arm,
                                                                 terminal_text_sha256=sha("hello"), stable_text_sha256=sha("hello"),
                                                                 formatted_text_sha256=sha("hello"), publication_id=publication_id,
                                                                 formatter_configuration_sha256=sha(arm), formatted_from_sha256=sha("hello"),
                                                                 observed_at=committed_at, ns=commit_ns),
                                              raw_terminal=dict(pc_clock_id=arm, terminal="text", raw_text_sha256=sha("hello"),
                                                                observed_at=terminal_at, covered_through_frame=16000,
                                                                qpc_ns=commit_ns - 50_000_000),
                                              boundary_review=dict(source="independent_boundary_review", observer_id="reviewer",
                                                                   run_id=arm, raw_text_sha256=sha("hello"),
                                                                   publication_id=publication_id, rendered_text_sha256=sha("hello"),
                                                                   premature_endpoint=False, tail_omission=False)))

    def receipt(self, filename, rows):
        path = self.root / filename
        raw = "".join(json.dumps(row) + "\n" for row in rows).encode("utf-8")
        path.write_bytes(raw)
        return dict(path=filename, sha256=hashlib.sha256(raw).hexdigest())

    def score(self, *, source_timings=None):
        self.settings["speech_boundaries"] = self.receipt("boundaries.jsonl", self.cases)
        sources = {}
        for arm, rows in (source_timings or self.timings).items():
            sources[arm] = {}
            for kind, source in TIMING_SOURCES.items():
                events = [dict({key: item[key] for key in ("utterance_id", "run_id", "configuration_sha256", "audio_sha256",
                                                          "connection_epoch", "request_id")}, source=source, event=item[kind])
                          for item in rows]
                sources[arm][kind] = self.receipt(f"{arm}-{kind}.jsonl", events)
        record = dict(timing={arm: self.receipt(f"{arm}-time.jsonl", rows) for arm, rows in self.timings.items()},
                      predictions={arm: self.receipt(f"{arm}.jsonl", rows) for arm, rows in self.predictions.items()}, sources=sources)
        spec = latency_spec(self.policy, self.g08, {"latency": self.settings}, record, self.root,
                            {"speakers": 30}, self.targets, self.inputs)
        return score_latency(spec, self.root, self.evidence, self.targets, self.groups,
                             self.observed, self.publications, self.critical)

    def test_latency_pass_needs_same_pair_quality_and_critical_custody(self):
        status, measurements = self.score()
        self.assertEqual(status, "pass")
        self.assertEqual(measurements["timing"]["baseline_quantile_ms"], [1000.0, 1000.0])
        self.assertEqual(measurements["timing"]["candidate_quantile_ms"], [600.0, 600.0])
        self.critical["measurement"]["custody_seal_verified"] = False
        self.assertEqual(self.score()[0], "undetermined")
        self.critical["measurement"]["custody_seal_verified"] = True
        self.critical["status"] = "fail"
        self.assertEqual(self.score()[0], "fail")

    def test_missing_terminal_text_cannot_improve_latency(self):
        last = self.timings["candidate"].pop()
        with self.assertRaisesRegex(ValueError, "omitted a frozen case"):
            self.score()
        last["stable_commit"] = None
        last["boundary_review"].update(raw_text_sha256=None, publication_id=None, rendered_text_sha256=None)
        last["raw_terminal"].update(terminal="no_text", raw_text_sha256=None)
        self.timings["candidate"].append(last)
        self.observed["candidate"][self.ids[-1]].update(terminal="no_text", raw_text_sha256=None)
        self.publications["candidate"][self.ids[-1]].update(outcome="not_published", publication_id=None, published_text="")
        self.predictions["candidate"][-1]["raw_text"] = ""
        status, measurements = self.score()
        self.assertEqual(status, "fail")
        self.assertEqual(measurements["missing_stable_text"]["candidate"], 1)
        self.assertIsNone(measurements["timing"])

    def test_early_and_truncated_results_do_not_pass(self):
        first = self.timings["candidate"][0]
        first["boundary_review"]["tail_omission"] = True
        self.timings["baseline"][1]["boundary_review"]["tail_omission"] = True
        status, measurements = self.score()
        self.assertEqual(status, "fail")
        self.assertEqual(measurements["new_boundary_errors"]["tail_omission"], 1)
        first["boundary_review"]["tail_omission"] = False
        first["stable_commit"]["ns"] = 499_000_000
        with self.assertRaisesRegex(ValueError, "before the earliest plausible speech boundary"):
            self.score()
        first["stable_commit"]["ns"] = 1_100_000_000
        first["stable_commit"].update(stable_text_sha256=sha("valid text before formatting"),
                                      formatted_from_sha256=sha("valid text before formatting"))
        self.timings["baseline"][1]["boundary_review"]["tail_omission"] = False
        self.assertEqual(self.score()[0], "pass")
        first["stable_commit"]["formatted_text_sha256"] = sha("different publication")
        with self.assertRaisesRegex(ValueError, "observed publication"):
            self.score()

    def test_summary_cannot_move_the_observed_replay_clock_or_terminal(self):
        sources = deepcopy(self.timings)
        first = self.timings["candidate"][0]
        first["capture"]["anchors"][0]["pc_qpc_ns"] = [100_000_000, 100_000_000]
        first["capture"]["anchors"][1]["pc_qpc_ns"] = [1_100_000_000, 1_100_000_000]
        with self.assertRaisesRegex(ValueError, "independently captured replay event"):
            self.score(source_timings=sources)
        self.timings = sources
        self.timings["candidate"][0]["raw_terminal"]["covered_through_frame"] = 7999
        with self.assertRaisesRegex(ValueError, "did not process the speech endpoint"):
            self.score()

    def test_terminal_cannot_claim_frames_not_yet_delivered(self):
        self.timings["candidate"][0]["raw_terminal"].update(qpc_ns=510_000_000, observed_at="2026-01-03T00:00:30.510Z")
        self.observed["candidate"][self.ids[0]]["terminal_at"] = "2026-01-03T00:00:30.510Z"
        with self.assertRaisesRegex(ValueError, "did not process the speech endpoint"):
            self.score()

    def test_replay_capture_must_cover_the_full_pcm(self):
        capture = self.timings["candidate"][0]["capture"]
        capture["anchors"][-1].update(frame=14000, pc_qpc_ns=[875_000_000, 875_000_000])
        with self.assertRaisesRegex(ValueError, "full observed PCM"):
            self.score()

    def test_same_audio_cannot_reuse_an_old_display_event(self):
        prereg, evidence = {}, {}
        for arm, arm_id in (("baseline", "B0"), ("candidate", "C1")):
            identity = dict(id=arm_id, configuration_sha256=sha(arm))
            prereg[arm] = identity
            publications = [dict(utterance_id=uid, audio_sha256=sha(uid), outcome="published", published_text="hello",
                                 run_id=arm if arm == "baseline" else "old-candidate", configuration_sha256=sha(arm),
                                 observed_at="2026-01-03T00:00:30Z", publication_id=f"{arm}:{uid}") for uid in self.ids]
            evidence[arm] = dict(**identity, kind="measured", run_id=arm, publication_source="observed_display",
                                 started_at="2026-01-03T00:00:00Z", completed_at="2026-01-03T00:06:00Z",
                                 final_publication=self.receipt(f"{arm}-display.jsonl", publications))
        with self.assertRaisesRegex(ValueError, "current measured run"):
            final_publications(self.policy, evidence, self.root, prereg, utc_time("2026-01-01T00:00:00Z"),
                               self.targets, {}, require_run_identity=True)


if __name__ == "__main__":
    unittest.main()
