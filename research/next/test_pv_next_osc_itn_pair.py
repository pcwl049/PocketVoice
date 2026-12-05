import json
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from pv_next_osc_audio_replay import PC_SHA
from pv_next_osc_itn_pair import EMPTY_TEXT_SHA, EXPECTED_MODEL, compare


class OscItnPairTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    @staticmethod
    def write(path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    def arm(self, name, *, environment_pcm="env", change_settings=False):
        folder = self.root / name
        folder.mkdir()
        cases = []
        for uid in ("spoken-control", "environment", *(f"environment-{i}" for i in range(13))):
            positive = uid == "spoken-control"
            udp = int(positive or (uid == "environment" and name == "on"))
            case = folder / uid
            case.mkdir()
            self.write(case / "config.json", dict(network=dict(host="127.0.0.1", port=100 if name == "on" else 101),
                                                   osc=dict(send=dict(ip="127.0.0.1", port=200)),
                                                   vad=dict(backend="changed" if change_settings else "firered")))
            pcm_identity = environment_pcm if uid == "environment" else uid
            terminal = "text" if udp else "no_text"
            text_sha = sha256(b"word").hexdigest()
            self.write(case / "worker-terminals.json", [dict(segment=1, samples=16000,
                                                             pcm_sha256=sha256(pcm_identity.encode()).hexdigest(),
                                                             terminal=terminal, text_bytes=4 if udp else 0,
                                                             raw_text_sha256=text_sha if udp else EMPTY_TEXT_SHA)])
            self.write(case / "osc-datagrams.json", [dict(kind="text", bytes=32, sha256=text_sha)] if udp else [])
            trace = ["[Replay] progress_samples=32000 mono_ms=2100",
                     "[Replay] input_samples=32000 sample_rate=16000 wall_ms=2000 max_lag_ms=10 start_mono_ms=100"]
            trace.extend(f"[AudioFlow] event={event} segment=1 mono_ms={stamp} samples={samples} age_ms=0"
                         for event, stamp, samples in (("queued", 2100, 16000), ("sent", 2101, 16000),
                                                       ("accepted", 2102, 0), (terminal, 2103, 0)))
            if udp:
                trace.extend(("[Timeline] event=osc_queued segment=1 mono_ms=2103",
                              "[Timeline] event=osc_sent segment=1 mono_ms=2104"))
            (case / "console.log").write_text("\n".join(trace), encoding="utf-8")
            cases.append(dict(id=uid, category=uid, samples=32000, wav_sha256=uid, original_sha256=uid,
                              candidate_exposure_only=not positive, covered_samples=None if positive else 31680,
                              exit_code=0, text_datagrams=udp, worker_text=udp, worker_segments=1))
        worker = dict(backend="sensevoice_cpu", model_sha256=EXPECTED_MODEL,
                      sherpa_onnx_version="fixture", use_itn=name == "on")
        self.write(folder / "report.json", dict(pc_sha256=PC_SHA, worker=worker, cases=cases))
        return folder

    def test_same_pcm_preserves_raw_terminal_and_osc_difference(self):
        result = compare(self.arm("on"), self.arm("off"))
        self.assertEqual(result["matched_non_target"], dict(cases=14, segments=14, on_text=1, off_text=0, on_osc=1, off_osc=0))
        self.assertFalse(result["qualifies_g04"])
        self.assertEqual(result["environment_pairing"], "complete")

    def test_changed_pcm_is_excluded_and_changed_configuration_is_refused(self):
        on = self.arm("on")
        off = self.arm("off", environment_pcm="different")
        result = compare(on, off)
        self.assertEqual(result["matched_non_target"]["cases"], 13)
        self.assertFalse(result["cases"][1]["same_pcm"])
        self.assertEqual(result["environment_pairing"], "partial")
        settings = off / "environment/config.json"
        updated = json.loads(settings.read_text())
        updated["vad"]["backend"] = "different"
        self.write(settings, updated)
        with self.assertRaisesRegex(ValueError, "settings changed"):
            compare(on, off)

    def test_positive_udp_without_matching_pc_terminal_is_refused(self):
        on, off = self.arm("on"), self.arm("off")
        trace = off / "spoken-control/console.log"
        trace.write_text(trace.read_text().replace("event=text segment=1", "event=no_text segment=1"))
        with self.assertRaisesRegex(ValueError, "PC trace does not reconcile"):
            compare(on, off)

    def test_malformed_observer_receipt_is_refused(self):
        on, off = self.arm("on"), self.arm("off")
        self.write(off / "spoken-control/osc-datagrams.json", [dict(kind="malformed", bytes=4, sha256=EMPTY_TEXT_SHA)])
        with self.assertRaisesRegex(ValueError, "Malformed terminal or OSC receipt"):
            compare(on, off)


if __name__ == "__main__":
    unittest.main()
