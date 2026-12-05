"""Synthetic timing controls; no real microphone, app or VRChat observations."""
import json
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

from pv_next_blind_review import digest
from pv_next_confirmation_blind import statement_bytes
from pv_next_decisions import decide
from pv_next_eval import RULES, validate_manifest
from pv_next_response import METHOD, SOURCE_CHANNELS, after, paired_quantiles
from test_pv_next_eval import row, sha


class ResponseTests(unittest.TestCase):
    def test_measured_endpoint_uncertainty_and_paired_quantile(self):
        self.assertEqual(after((1_000_000, 2_000_000), 3_000_000), (1.0, 2.0))
        with self.assertRaisesRegex(ValueError, "earliest"):
            after((4_000_000, 5_000_000), 3_000_000)
        groups = {0: ([(200, 200)], [(100, 100)]), 1: ([(100, 105)], [(300, 315)])}
        value = paired_quantiles(groups, fraction=.95, confidence=.95, resamples=250, seed=8)
        self.assertEqual(value["baseline_quantile_ms"], [200, 200])
        self.assertEqual(value["candidate_quantile_ms"], [300, 315])
        self.assertLess(value["relative_degradation_interval"][0], 0)
        self.assertGreater(value["relative_degradation_interval"][1], 1)

    def test_frozen_microphone_send_display_and_failure_cases(self):
        with tempfile.TemporaryDirectory() as work:
            self.run_confirmation(Path(work))

    def run_confirmation(self, root):
        def write(name, value, *, jsonl=False):
            path = root / name
            path.write_text("".join(json.dumps(item) + "\n" for item in value) if jsonl else
                            json.dumps(value), encoding="utf-8")
            return dict(path=name, sha256=digest(path))

        config = Path(__file__).parent / "configs/gates.json"
        policy = json.loads(config.read_text(encoding="utf-8"))
        policy["status"] = "frozen"
        g05 = next(item for item in policy["gates"] if item["id"] == "G05")
        g05["normal_load"]["formal_load_definition"] = dict(id="frozen-normal", primary_device_id="synthetic-phone")
        gates = write("gates.json", policy)
        fixture = [row(f"fixture-{i:04d}", "confirmation", research_role="D-core",
                       language_tags=[["zh"], ["en"], ["zh", "en"]][i % 3]) for i in range(1000)]
        _, split_hash = validate_manifest(fixture)
        selected = fixture[:24]
        cases = {item["utterance_id"]: dict(scenario="short") for item in selected}
        rights = dict(scope="G05 paired microphone and display", custodian_id="synthetic-custodian",
                      authorized_at="2025-12-31T00:00:00Z", audio_sha256=sorted(item["audio_sha256"] for item in selected))
        prereg = dict(schema_version=1, scope="D-core", gates_sha256=gates["sha256"], split_hash=split_hash,
                      normalization=RULES, frozen_at="2026-01-01T00:00:00Z",
                      g05=dict(method=METHOD, cases=write("cases.json", cases), rights=write("rights.json", rights),
                               streaming_enabled=False, max_clock_drift_ppm=100, max_anchor_width_ns=10000,
                               min_clusters=8, resamples=250, seed=72))
        evidence = dict(schema_version=1, scope="D-core", response={}, manifest=write("manifest.jsonl", fixture, jsonl=True))
        observations = {}

        def recorder_source(arm, channel):
            name = {
                "hardware_clock": "microphone_timing", "manual_boundaries": "microphone_timing",
                "stable_commits": "pc_publication_timing", "sender_capture": "pc_publication_timing",
                "receiver_capture": "vrchat_display_timing",
            }[channel]
            fields = ("run_id", "configuration_sha256", "utterance_id", "audio_sha256", *SOURCE_CHANNELS[channel])
            return write(f"{arm}-{channel}.jsonl", [
                dict({field: entry[field] for field in fields}, channel=channel, annotator_id="synthetic-annotator")
                for entry in observations[arm][name]], jsonl=True)

        for arm, arm_id in (("baseline", "B0"), ("candidate", "C1")):
            binding = dict(id=arm_id, configuration_sha256=sha(arm_id))
            prereg[arm] = binding
            run = dict(**binding, run_id=arm_id + "-fixture", kind="measured",
                       started_at="2026-01-02T00:00:00Z", completed_at="2026-01-02T01:00:00Z",
                       publication_source="observed_display",
                       timing_conditions=dict(load_id="frozen-normal", device_id="synthetic-phone",
                                              model_ready=True, clients=1, prior_backlog=False,
                                              normal_channel_capacity=True, streaming_enabled=False,
                                              pc_phone_transport="stable_local_network", operator_id="synthetic-operator"))
            publications = [dict(utterance_id=item["utterance_id"], audio_sha256=item["audio_sha256"],
                                 outcome="published", published_text=item["utterance_id"]) for item in fixture]
            run["final_publication"] = write(arm + "-publication.jsonl", publications, jsonl=True)
            tables = dict(microphone_timing=[], pc_publication_timing=[], vrchat_display_timing=[])
            for i, source in enumerate(selected):
                uid = source["utterance_id"]
                fields = dict(utterance_id=uid, audio_sha256=source["audio_sha256"], run_id=run["run_id"],
                              configuration_sha256=binding["configuration_sha256"])
                clock = dict(pc_clock_id=arm + "-qpc", recorded_pcm_sha256=sha(arm + uid))
                start = (1 + i * 4) * 1_000_000_000
                end = start + 1_000_000_000
                anchors = [dict(frame=frame, pc_qpc_ns=[anchor - 1000, anchor + 1000], timestamp_valid=True)
                           for frame, anchor in ((0, start), (16000, end))]
                tables["microphone_timing"].append(dict(**fields, **clock, input_kind="physical_microphone",
                    annotation="human_verified_speech", continuous=True, anchors=anchors, sample_rate=16000,
                    first_speech_frames=[0, 0], last_speech_frames=[16000, 16000], source_segments=[i + 1]))
                final = end + (550 if arm == "candidate" else 600) * 1_000_000
                fragments = []
                for j in (1, 2):
                    text = f"{uid}-{j}".encode() + b"\x00"
                    packet = b"/chatbox/input\x00\x00,sTF\x00\x00\x00\x00" + text + b"\x00" * (-len(text) % 4)
                    fragments.append(dict(fragment_id=f"{uid}-{j}", sent_ns=final + j * 100_000_000,
                                          outcome="sent_nonempty", packet_sha256=hashlib.sha256(packet).hexdigest(),
                                          udp_payload_hex=packet.hex()))
                admitted = [dict(fragment_id=fragment["fragment_id"], packet_sha256=fragment["packet_sha256"],
                                 queued_ns=final, eligible_ns=final) for fragment in fragments]
                tables["pc_publication_timing"].append(dict(**fields, **clock, connection_epoch="1",
                    final_commit_ns=final, final_state="stable_nonempty_commit", publication_id=uid,
                    stable_text_sha256=sha(uid), commit_segment=i + 1,
                    expected_packets=[packet["packet_sha256"] for packet in admitted],
                    audio_tasks=[dict(segment=i + 1, queued_ns=end + 50_000_000, sent_ns=end + 100_000_000,
                                      terminal_ns=end + 350_000_000, outcome="text", reply_text_sha256=sha(uid))],
                    fragments=fragments, eligible_fragments=admitted))
                tables["vrchat_display_timing"].append(dict(**fields, surface="VRChat", observer_id="synthetic-observer",
                    publication_id=uid, rendered_text_sha256=sha(uid), receiver_clock_id="other-clock",
                    fragments=[dict(fragment_id=fragment["fragment_id"], packet_sha256=fragment["packet_sha256"],
                                    rendered_fragment_sha256=sha(fragment["fragment_id"]),
                                    observed_ns=j + 1) for j, fragment in enumerate(fragments)]))
            for name, entries in tables.items():
                run[name] = write(f"{arm}-{name}.jsonl", entries, jsonl=True)
            evidence[arm] = run
            observations[arm] = tables
            run["timing_sources"] = {channel: recorder_source(arm, channel) for channel in SOURCE_CHANNELS}

        def update(name, channel=None, arm="candidate"):
            evidence[arm][name] = write(f"{arm}-{name}.jsonl", observations[arm][name], jsonl=True)
            if channel:
                evidence[arm]["timing_sources"][channel] = recorder_source(arm, channel)

        def result(trust=None, include=False):
            evidence["preregistration"] = write("prereg.json", prereg)
            report = decide(root / "gates.json", root / write("evidence.json", evidence)["path"],
                            trusted_signers=trust, include_custody_statement=include)
            self.assertIsNone(report["release_claim"])
            return next(item for item in report["gates"] if item["id"] == "G05")

        pending = result(include=True)
        self.assertEqual(pending["status"], "undetermined")
        self.assertIn("measurement", pending, pending)
        self.assertEqual(pending["measurement"]["per_arm"]["candidate"]["vrchat_observed_fragments"], 48)
        self.assertEqual(pending["measurement"]["metrics"]["short_final"]["P95"]["candidate_quantile_ms"],
                         [549.999, 550.001])
        statement = root / "custody.json"
        statement.write_bytes(statement_bytes(pending["custody_statement"]))
        key = root / "test-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g05", "-f", str(key), str(statement)],
                       check=True, capture_output=True)
        trust = root / "allowed-signers"
        trust.write_text("synthetic-custodian " + (root / "test-key.pub").read_text(), encoding="utf-8")
        evidence["response"]["custody_seal"] = {
            "statement": dict(path="custody.json", sha256=digest(statement)),
            "signature": dict(path="custody.json.sig", sha256=digest(root / "custody.json.sig")),
        }
        passed = result(trust)
        self.assertEqual(passed["status"], "pass", passed)
        self.assertTrue(passed["measurement"]["custody_seal_verified"])

        capture = observations["candidate"]["microphone_timing"][0]
        capture["anchors"][1]["timestamp_valid"] = False
        update("microphone_timing", "hardware_clock")
        self.assertIn("timestamp invalid", result()["missing"][0])
        capture["anchors"][1]["timestamp_valid"] = True
        update("microphone_timing", "hardware_clock")
        for anchor in capture["anchors"]:
            anchor["pc_qpc_ns"] = [point + 200_000_000 for point in anchor["pc_qpc_ns"]]
        update("microphone_timing")
        self.assertIn("original hardware_clock", result()["missing"][0])
        for anchor in capture["anchors"]:
            anchor["pc_qpc_ns"] = [point - 200_000_000 for point in anchor["pc_qpc_ns"]]
        update("microphone_timing")

        view = observations["candidate"]["vrchat_display_timing"][0]
        fragment = view["fragments"].pop()
        update("vrchat_display_timing", "receiver_capture")
        self.assertIn("missing a fragment", result()["missing"][0])
        view["fragments"].append(fragment)
        update("vrchat_display_timing", "receiver_capture")

        physical_sends = observations["candidate"]["pc_publication_timing"][0]["fragments"]
        missing_send = physical_sends.pop()
        update("pc_publication_timing", "sender_capture")
        self.assertIn("admitted text fragments", result()["missing"][0])
        admission = observations["candidate"]["pc_publication_timing"][0]["eligible_fragments"].pop()
        displayed = view["fragments"].pop()
        update("pc_publication_timing", "sender_capture")
        update("vrchat_display_timing", "receiver_capture")
        self.assertIn("stable publication packet plan", result()["missing"][0])
        observations["candidate"]["pc_publication_timing"][0]["eligible_fragments"].append(admission)
        view["fragments"].append(displayed)
        physical_sends.append(missing_send)
        update("pc_publication_timing", "sender_capture")
        update("vrchat_display_timing", "receiver_capture")

        task = observations["candidate"]["pc_publication_timing"][0]["audio_tasks"][0]
        queued_ns = task["queued_ns"]
        task["queued_ns"] = 0
        # A later request on the same monotonic clock exceeds the queue cap.
        task2 = observations["candidate"]["pc_publication_timing"][1]["audio_tasks"][0]
        queued_ns2 = task2["queued_ns"]
        task2["queued_ns"] = 0
        update("pc_publication_timing", "sender_capture")
        self.assertEqual(result()["measurement"]["per_arm"]["candidate"]["queue_age_violations"], 1)
        self.assertIn("does not match", result(trust)["missing"][0])
        task["queued_ns"] = queued_ns
        task2["queued_ns"] = queued_ns2
        update("pc_publication_timing", "sender_capture")

        sent = physical_sends[0]
        correct_bytes = sent["udp_payload_hex"]
        sent["udp_payload_hex"] = "00"
        update("pc_publication_timing", "sender_capture")
        self.assertIn("UDP bytes differ", result()["missing"][0])
        sent["udp_payload_hex"] = correct_bytes
        update("pc_publication_timing", "sender_capture")

        shown = view["fragments"][0]
        correct_text = shown["rendered_fragment_sha256"]
        shown["rendered_fragment_sha256"] = sha("different rendered fragment")
        update("vrchat_display_timing", "receiver_capture")
        self.assertIn("text in the actual UDP packet", result()["missing"][0])
        shown["rendered_fragment_sha256"] = correct_text
        update("vrchat_display_timing", "receiver_capture")

        dropped = physical_sends[1]
        dropped.update(outcome="expired", terminal_ns=dropped["sent_ns"] + 7_000_000_000)
        view["fragments"].pop()
        update("pc_publication_timing", "sender_capture")
        update("vrchat_display_timing", "receiver_capture")
        lost = result(include=True)
        self.assertEqual(lost["measurement"]["per_arm"]["candidate"]["text_terminal_failures"], 1)
        self.assertEqual(lost["measurement"]["per_arm"]["candidate"]["queue_age_violations"], 1)
        failed_statement = root / "failed-custody.json"
        failed_statement.write_bytes(statement_bytes(lost["custody_statement"]))
        subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g05", "-f", str(key),
                        str(failed_statement)], check=True, capture_output=True)
        evidence["response"]["custody_seal"] = {
            "statement": dict(path=failed_statement.name, sha256=digest(failed_statement)),
            "signature": dict(path="failed-custody.json.sig", sha256=digest(root / "failed-custody.json.sig")),
        }
        self.assertEqual(result(trust)["status"], "fail")

        evidence["candidate"]["timing_conditions"]["prior_backlog"] = True
        self.assertIn("normal-load conditions", result()["missing"][0])
