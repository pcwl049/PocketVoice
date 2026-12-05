"""Verify the paired device and PC traces from the live QNN queue capacity experiment."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
from statistics import median

from pv_next_audio_outcomes import AUDIO, delivery_issues, summarize
from pv_next_eval import require


ROW = re.compile(r"stage=(\w+) segment=(\d+) samples=(\d+) mono_us=(\d+) sent=([01]) decode_us=(\d+)")
STAGES = {"received", "worker_start", "accepted", "text", "no_text"}
TRUNCATION = re.compile(r"Number of input frames (\d+) is too large\. Truncate it to (\d+) frames")


def load(path):
    return json.loads(path.read_bytes())


def stats(values, scale):
    ordered = sorted(values)
    require(bool(ordered), "Missing timing observations")
    return dict(median=median(ordered) / scale, p95=ordered[(95 * len(ordered) + 99) // 100 - 1] / scale,
                max=ordered[-1] / scale)


def arm_summary(folder, cap):
    configured = load(folder / "arm-result.json")
    require(configured["cap"] == cap and configured["pass"] and configured["port_closed"],
            "An engineering arm did not finish or close cleanly")
    pc_raw = (folder / "pc-console.log").read_text(encoding="utf-8-sig")
    android = (folder / "android-queue.log").read_text(encoding="utf-8")
    udp = Counter(item["kind"] for item in load(folder / "osc-datagrams.json"))
    replay = summarize(pc_raw)
    require(replay["input_samples"] == 4800000 and replay["duration_s"] >= 300 and
            not delivery_issues(pc_raw, replay, udp), "Incomplete 1x input or terminal delivery")
    require(re.findall(r"^stopped dropped_jobs=(\d+)$", android, re.MULTILINE) == ["0"],
            "Missing clean native queue stop or observed dropped jobs")

    pc_events = {}
    for kind, raw_id, tick, samples, _ in AUDIO.findall(pc_raw):
        segment = int(raw_id)
        record = pc_events.setdefault(segment, {})
        require(kind not in record, "Duplicate PC request event")
        record[kind] = (int(tick), int(samples))
    phone_events = {}
    truncations = []
    decoding_segment = None
    for line in android.splitlines():
        if warning := TRUNCATION.search(line):
            require(decoding_segment is not None, "A QNN truncation warning has no active request")
            truncations.append(dict(segment=decoding_segment, input_frames=int(warning[1]),
                                    graph_frame_limit=int(warning[2])))
        if not line.startswith("stage="):
            continue
        match = ROW.fullmatch(line)
        require(match is not None and match[1] in STAGES, f"Unexpected Android queue state: {line}")
        stage, raw_id, samples, tick, sent, decode_us = match.groups()
        segment = int(raw_id)
        record = phone_events.setdefault(segment, {})
        require(stage not in record, "Duplicate Android request event")
        record[stage] = (int(tick), int(samples), int(sent), int(decode_us))
        if stage == "accepted":
            require(decoding_segment is None, "Android reports more than one active decoder request")
            decoding_segment = segment
        if stage in {"text", "no_text"}:
            require(decoding_segment == segment, "Android outcome does not match its active decoder")
            decoding_segment = None
    require(pc_events.keys() == phone_events.keys(), "PC and Android disagree on request IDs")

    delays, decodes, network, lengths, pc_delays = [], [], [], [], []
    for segment, pc in pc_events.items():
        phone = phone_events[segment]
        outcomes = {"text", "no_text"} & pc.keys()
        require(len(outcomes) == 1, "A request lacks exactly one terminal state")
        terminal, = outcomes
        require(pc.keys() == {"queued", "sent", "accepted", terminal} and
                phone.keys() == {"received", "worker_start", "accepted", terminal},
                "A request lacks the paired queue or delivery events")
        samples = pc["sent"][1]
        require(samples > 0 and pc["queued"][1] == samples and all(item[1] == samples for item in phone.values())
                and (not cap or samples <= cap), "Request size changed between endpoints or exceeded the cap")
        require(phone["accepted"][2] == phone[terminal][2] == 1, "Android did not write an acceptance or terminal")
        require(phone["received"][0] <= phone["worker_start"][0] <= phone["accepted"][0] <= phone[terminal][0]
                and pc["queued"][0] <= pc["sent"][0] <= pc["accepted"][0] <= pc[terminal][0],
                "Request timestamps are out of order on their local clock")
        lengths.append(samples)
        pc_delays.append(pc["sent"][0] - pc["queued"][0])
        network.append(pc["accepted"][0] - pc["sent"][0])
        delays.append(phone["worker_start"][0] - phone["received"][0])
        decodes.append(phone[terminal][3])
    totals = replay["totals"]
    osc_max_wait = max((minute.get("osc_max_single_segment_wait_ms", 0)
                        for minute in replay["minutes"].values()), default=0)
    return dict(requests=len(pc_events), sent_audio_samples=sum(lengths), largest_request_samples=max(lengths),
                text=totals.get("text_count", 0), no_text=totals.get("no_text_count", 0),
                independent_osc_text=udp["text"], pc_send_to_accept_ms=stats(network, 1),
                pc_audio_queue_wait_ms=stats(pc_delays, 1), pc_osc_max_single_segment_wait_ms=osc_max_wait,
                android_queue_wait_ms=stats(delays, 1000), android_decode_ms=stats(decodes, 1000),
                android_decode_total_seconds=sum(decodes) / 1_000_000, replay_lag_max_ms=replay["max_replay_lag_ms"],
                qnn_truncations=truncations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run = load(args.run / "result.json")
    require(run["scratch_removed"] and run["daily_apk_after"] == run["daily_apk_before"],
            "The isolated device run did not complete cleanly")
    result = dict(scope="real signed native engine, production queue and network in isolated Android shell; local OSC",
                  candidate_apk_sha256=run["candidate_apk_sha256"], pc_sha256=run["pc_sha256"],
                  fixture_sha256=run["fixture_sha256"], arms={})
    for name, cap in (("unlimited", 0), ("cap-128000", 128000)):
        result["arms"][name] = arm_summary(args.run / name, cap)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
