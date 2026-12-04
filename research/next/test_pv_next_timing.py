import unittest

from pv_next_timing import analyze


def pc(segment, stage, ts):
    return f"[Info] [Timeline] event={stage} segment={segment} mono_ms={ts}"


def android(segment, stage, ts, connection=4, run=700):
    return (f"I/STT: PV_TIMING run_us={run} connection={connection} segment={segment} "
            f"final=1 stage={stage} mono_us={ts} path=inference configured_backend=qwen3_asr_ar1_qnn")


class TimingTests(unittest.TestCase):
    def test_same_id_different_clock_origins_and_order(self):
        h = [pc(11, "text_received", 9900100), pc(11, "audio_send_begin", 9900000),
             pc(11, "text_committed", 9900125), pc(11, "osc_sent", 9900133)]
        a = [android(11, "network_callback", 800), android(11, "worker_start", 2800),
             android(11, "reply_write_done", 48800)]
        report = analyze(h, a, "pc_timeline", 700, 4)
        req = report["requests"][0]
        self.assertEqual(report["coverage"], {"joined": 1})
        self.assertEqual(req["host"]["durations_ms"]["pc_roundtrip_ms"], 100)
        self.assertEqual(req["host"]["durations_ms"]["pc_receive_to_commit_ms"], 25)
        self.assertEqual(req["host"]["durations_ms"]["pc_commit_to_osc_send_ms"], 8)
        self.assertTrue(req["commit_in_joined_request"])
        self.assertEqual(req["android"]["durations_ms"]["android_callback_to_reply_write_ms"], 48)

    def test_fragments_and_unclocked_stage_preserve_commit(self):
        h = [pc(11, "audio_send_begin", 10), pc(11, "text_received", 20), pc(11, "text_committed", 25),
             "[Timeline] event=audio_staged segment=12", pc(11, "osc_sent", 30), pc(11, "osc_sent", 1600)]
        a = [android(11, "network_callback", 2), android(11, "reply_write_done", 50)]
        res = analyze(h, a, "pc_timeline", 700, 4)
        self.assertEqual(res["diagnostics"], {"unclocked_audio_stage": 1})
        req = res["requests"][0]
        self.assertEqual(req["status"], "joined")
        self.assertEqual(req["host"]["stages"]["osc_sent"], 2)
        self.assertEqual(req["host"]["durations_ms"]["pc_commit_to_first_osc_send_ms"], 5)
        self.assertEqual(req["host"]["durations_ms"]["pc_commit_to_last_osc_send_ms"], 1575)
        self.assertNotIn("pc_commit_to_osc_send_ms", req["host"]["durations_ms"])
        self.assertTrue(req["commit_in_joined_request"])
        self.assertFalse(analyze([line for line in h if "text_committed" not in line], a,
                                 "pc_timeline", 700, 4)["requests"][0]["commit_in_joined_request"])

    def test_different_id_or_connection_never_matched(self):
        h = [pc(11, "audio_send_begin", 1), pc(11, "text_received", 2)]
        a = [android(11, "network_callback", 1, connection=5),
             android(12, "network_callback", 1)]
        report = analyze(h, a, "pc_timeline", 700, 4)
        self.assertEqual(report["coverage"], {"android_missing": 1, "host_missing": 1})
        self.assertEqual(report["android_outside_binding_segments"], [11])

    def test_duplicates_and_inverted_phases(self):
        h = [pc(1, "audio_send_begin", 2), pc(1, "text_received", 1),
             pc(2, "audio_send_begin", 2), pc(2, "audio_send_begin", 2)]
        a = [android(1, "network_callback", 999), android(1, "reply_write_done", 1000),
             android(2, "network_callback", 1)]
        self.assertEqual(analyze(h, a, "pc_timeline", 700, 4)["coverage"],
                         {"invalid_order": 1, "ambiguous_duplicate": 1})

    def test_soak_durations_without_android_coverage(self):
        result = analyze(['{"segment": 1, "response_ms": 5.2}'], [], "soak_responses", 700, 4)
        self.assertEqual(result["coverage"], {"android_missing": 1})
        self.assertEqual(result["requests"][0]["host"]["durations_ms"], {"host_soak_response_ms": 5.2})

    def test_android_no_reply_not_successful(self):
        result = analyze(['{"segment": 1, "response_ms": 5.2}'],
                         [android(1, "network_callback", 1), android(1, "no_reply_too_short", 3)],
                         "soak_responses", 700, 4)
        self.assertEqual(result["coverage"], {"missing_successful_reply": 1})


if __name__ == "__main__":
    unittest.main()
