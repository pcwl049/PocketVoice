from hashlib import sha256
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
import wave

from pv_next_replay_spans import verify


def fixture(path):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(struct.pack("<6h", -32768, 8192, -2048, 4096, 32767, 16384))
    samples = [-1.0, .25, 0.0, 32767 / 32768, .5]
    digest = sha256(struct.pack("<5f", *samples)).hexdigest()
    spans = [
        dict(kind="wav", chunk_offset=0, samples=2, wav_first=0, window_id=1),
        dict(kind="silence", chunk_offset=2, samples=1),
        dict(kind="wav", chunk_offset=3, samples=2, wav_first=4, window_id=2),
    ]
    flow = lambda event, segment, count, tick: dict(type="audio_flow", event=event, connection=1, segment=segment,
                                                   samples=count, qpc_ticks=tick)
    return [
        dict(type="header", schema_version=3, qpc_frequency_hz=100, input="realtime_wav",
             audio_provenance=0, replay_spans=1, content_hashes=1),
        dict(type="replay_source", samples=6, wav_sha256=sha256(path.read_bytes()).hexdigest()),
        flow("connection_opened", 0, 0, 1),
        dict(type="replay_progress", samples=0, qpc_ticks=2),
        dict(type="replay_vad_window", window_id=1, generation=0, padded_first=0,
             speech_first=0, speech_end=2, padded_end=2),
        dict(type="replay_vad_window", window_id=2, generation=0, padded_first=3,
             speech_first=4, speech_end=5, padded_end=6),
        dict(type="replay_audio_plan", segment=1, generation=0, samples=5,
             pcm_sha256=digest, qpc_ticks=3, spans=spans),
        flow("queued", 1, 5, 4), flow("send_begin", 1, 5, 5), flow("sent", 1, 5, 6),
        flow("accepted", 1, 0, 7), flow("no_text", 1, 0, 8), flow("connection_closed", 0, 0, 9),
        dict(type="replay_progress", samples=6, qpc_ticks=10),
        dict(type="end", capture_ok=1),
    ]


class ReplaySpanTests(unittest.TestCase):
    def test_matches_wav_pcm_and_retains_no_text_terminal(self):
        with TemporaryDirectory() as directory:
            wav = Path(directory) / "source.wav"
            rows = fixture(wav)
            physical_audio = [dict(segment=1, samples=5, pcm_sha256=rows[6]["pcm_sha256"])]
            report = verify(rows, wav, physical_audio)
            self.assertTrue(report["audio_receiver_matches"])
            self.assertEqual(report["outcomes"], {"no_text": 1})
            self.assertEqual(report["verified_requests"][0]["spans"], rows[6]["spans"])
            self.assertEqual(report["verified_requests"][0]["outcome"], "no_text")

            rows[6]["pcm_sha256"] = "1" * 64
            with self.assertRaisesRegex(ValueError, "Rebuilt PCM differs"):
                verify(rows, wav)

    def test_rejects_out_of_range_wav_coordinates_and_missing_mode(self):
        with TemporaryDirectory() as directory:
            wav = Path(directory) / "source.wav"
            rows = fixture(wav)
            rows[6]["spans"][-1]["wav_first"] = 5
            with self.assertRaisesRegex(ValueError, "outside admitted capture coverage or the replay WAV"):
                verify(rows, wav)

            rows = fixture(wav)
            rows[0].pop("replay_spans")
            with self.assertRaisesRegex(ValueError, "Missing replay span declaration"):
                verify(rows, wav)

    def test_no_text_must_have_no_stable_commit(self):
        with TemporaryDirectory() as directory:
            wav = Path(directory) / "source.wav"
            rows = fixture(wav)
            rows.insert(-1, dict(type="stable_text", segment=1, bytes=5, text_sha256="a" * 64, qpc_ticks=10))
            with self.assertRaisesRegex(ValueError, "NoText replay request also contains a text publication"):
                verify(rows, wav)
