"""Verify paced consumption of the frozen annotated WAV from its runtime audit."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from pv_next_eval import require, valid_hash


RATE = 16000
NS = 1_000_000_000
KINDS = ("short", "medium", "long")


def covered(first, end, low, high):
    return max(0, min(end, high) - max(first, low))


def annotate(timeline, total):
    require(timeline.get("rate") == RATE and timeline.get("total_samples") == total, "Wrong annotated source length")
    cursor, blocks = 0, []
    for block in timeline["blocks"]:
        low, high, pause = (block[key] for key in ("start_sample", "end_sample", "pause_after_samples"))
        kind = block["kind"]
        require(all(type(value) is int for value in (low, high, pause))
                and low == cursor and low < high <= total and pause >= 0 and kind in KINDS,
                "Invalid or unaligned annotated source block")
        previous = low
        for start, stop in block["rttm_marked_spans"]:
            require(type(start) is int and type(stop) is int and previous <= start < stop <= high,
                    "Invalid or overlapping reference speech span")
            previous = stop
        blocks.append((low, high, kind, block["rttm_marked_spans"]))
        cursor = high + pause
    require(cursor == total, "Timeline does not cover the frozen PCM")
    return blocks


def verify(records, binding, timeline, max_rate_drift_ppm):
    require(len(records) >= 2 and records[-1] == {"type": "end", "capture_ok": 1},
            "Replay did not close successfully")
    header = records[0]
    frequency = header.get("qpc_frequency_hz")
    require(header.get("type") == "header" and header.get("schema_version") == 3
            and header.get("input") == "realtime_wav" and header.get("content_hashes") == 1
            and header.get("target_rate") == RATE and not header.get("audio_provenance")
            and type(frequency) is int and frequency > 0, "Expected a hashed, paced replay audit")
    require(all(row.get("type") not in {"header", "end"} for row in records[1:-1]),
            "Replay audit contains an internal header or closing marker")
    require(type(max_rate_drift_ppm) is int and 0 <= max_rate_drift_ppm <= 10_000, "Invalid frozen replay tolerance")
    total = binding["planned_samples"]
    wav_hash = binding["inputs"]["wav"]["sha256"]
    require(type(total) is int and total > 0 and binding["sample_rate"] == RATE and valid_hash(wav_hash),
            "Invalid frozen replay input")
    sources = [row for row in records if row["type"] == "replay_source"]
    require(sources == [dict(type="replay_source", samples=total, wav_sha256=wav_hash)],
            "Runtime WAV differs from the bound input")
    progress = [row for row in records if row["type"] == "replay_progress"]
    require(len(progress) >= 2 and progress[0]["samples"] == 0 and progress[-1]["samples"] == total,
            "Replay progress is missing the start or exact input end")
    require(records.index(sources[0]) < records.index(progress[0]), "Replay source appeared after playback started")
    blocks = annotate(timeline, total)
    result = []
    max_observed_drift_ppm = 0
    for left, right in zip(progress, progress[1:]):
        first, end = left["samples"], right["samples"]
        begin, stop = left["qpc_ticks"], right["qpc_ticks"]
        require(all(type(value) is int for value in (first, end, begin, stop))
                and 0 <= first < end <= total and 0 < begin < stop
                and end - first <= RATE * 30 and stop - begin <= frequency * 60,
                "Missing, unordered or too widely spaced playback checkpoints")
        samples = end - first
        expected = (stop - begin) * RATE
        drift_scaled = abs(samples * frequency - expected) * 1_000_000
        require(drift_scaled <= expected * max_rate_drift_ppm,
                "Measured playback drift exceeds the frozen tolerance")
        max_observed_drift_ppm = max(max_observed_drift_ppm, (drift_scaled + expected - 1) // expected)
        segments = dict.fromkeys(KINDS, 0)
        marked = 0
        for low, high, kind, spans in blocks:
            segments[kind] += covered(first, end, low, high)
            marked += sum(covered(first, end, start, stop) for start, stop in spans)
        result.append(dict(start_ns=begin * NS // frequency, end_ns=stop * NS // frequency,
                           played_samples=samples, voiced_samples=marked, segment_samples=segments))
    return dict(scope="audited PCM consumption with frozen reference speech intervals",
                input_consumption_complete=True, windows=result, total_samples=total,
                annotated_speech_samples=sum(row["voiced_samples"] for row in result),
                allowed_playback_drift_ppm=max_rate_drift_ppm,
                maximum_observed_playback_drift_ppm=max_observed_drift_ppm)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("audit", "binding", "timeline", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--max-rate-drift-ppm", type=int, required=True)
    args = parser.parse_args()
    audit, binding, timeline = (getattr(args, name).read_bytes() for name in ("audit", "binding", "timeline"))
    plan = json.loads(binding)
    require(sha256(timeline).hexdigest() == plan["inputs"]["timeline"]["sha256"],
            "Reference timeline bytes changed")
    result = verify([json.loads(line) for line in audit.splitlines()], plan, json.loads(timeline),
                    args.max_rate_drift_ppm)
    result["inputs_sha256"] = {name: sha256(raw).hexdigest() for name, raw in
                               (("audit", audit), ("binding", binding), ("timeline", timeline))}
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
