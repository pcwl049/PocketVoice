"""Summarize the PC side of a single negotiated 1x replay, from its console log."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

REPLAY = re.compile(r"\[Replay\] input_samples=(\d+) sample_rate=(\d+) wall_ms=(\d+) max_lag_ms=(\d+) start_mono_ms=(\d+)")
PROGRESS = re.compile(r"\[Replay\] progress_samples=(\d+) mono_ms=(\d+)")
AUDIO = re.compile(r"\[AudioFlow\] event=(\w+) segment=(\d+) mono_ms=(\d+) samples=(\d+) age_ms=(\d+)")
OSC = re.compile(r"\[Timeline\] event=(osc_\w+) segment=(\d+) mono_ms=(\d+)")
DEVICE_FAILURES = {"device_busy", "device_invalid_audio", "device_capacity", "device_decode_failed",
                   "device_stopped", "device_stage_unavailable"}
COMPLETE = {"text", "no_text"}
TERMINALS = COMPLETE | DEVICE_FAILURES | {"timeout", "expired", "rejected"}


def summarize(console, *, allow_empty_audio=False):
    replay, = REPLAY.findall(console)
    total, rate, wall, max_lag, start = map(int, replay)
    if rate != 16000 or total <= 0 or wall < total * 1000 // rate:
        raise ValueError("Unexpected replay format, sample count or duration")
    minutes = defaultdict(Counter)
    played = 0
    for index, match in enumerate(PROGRESS.findall(console)):
        count, stamp = map(int, match)
        expected = min((index + 1) * 60 * rate, total)
        if count != expected or count <= played or stamp - start < count * 1000 // rate:
            raise ValueError("Invalid replay checkpoint")
        minutes[index]["input_samples"] = count - played
        minutes[index]["input_checkpoint_ms"] = stamp - start
        played = count
    if played != total:
        raise ValueError("Replay input was not fully accounted for")

    def minute(stamp):
        if stamp < start:
            raise ValueError("Event timestamp predates the replay clock")
        return minutes[(stamp - start) // 60000]

    flows = defaultdict(dict)
    osc = defaultdict(lambda: defaultdict(list))
    for event, seg, ts, samples, age in AUDIO.findall(console):
        seg, ts, samples, age = map(int, (seg, ts, samples, age))
        if event in flows[seg] or event not in TERMINALS | {"queued", "sent", "accepted"}:
            raise ValueError(f"Duplicate or unsupported audio event on segment {seg}")
        flows[seg][event] = (ts, samples, age)
    if not flows and not allow_empty_audio:
        raise ValueError("No negotiated audio flow records")
    totals = Counter()
    incomplete = []
    for seg, events in flows.items():
        first = events.get("queued") or events.get("rejected")
        if not first or first[1] <= 0:
            raise ValueError(f"Missing audio admission decision for segment {seg}")
        if "rejected" in events and len(events) != 1:
            raise ValueError(f"Locally rejected segment {seg} has later events")
        sent = events.get("sent")
        if sent and (sent[0] < first[0] or sent[1] != first[1]):
            raise ValueError(f"Invalid first send for segment {seg}")
        accepted = events.get("accepted")
        if accepted and (not sent or accepted[0] < sent[0]):
            raise ValueError(f"Acceptance precedes send for segment {seg}")
        ends = TERMINALS & events.keys()
        if len(ends) > 1:
            raise ValueError(f"Multiple terminal events for segment {seg}")
        if not ends:
            incomplete.append(seg)
        else:
            end, = ends
            if end in COMPLETE | DEVICE_FAILURES | {"timeout"}:
                if not sent or events[end][0] < (accepted or sent)[0]:
                    raise ValueError(f"Terminal precedes send or acceptance for segment {seg}")
            if end == "expired" and (sent or events[end][0] < first[0] or events[end][1] != first[1]):
                raise ValueError(f"Invalid queue expiry on segment {seg}")
        for event, (stamp, _, age) in events.items():
            row = minute(stamp)
            for bucket in (totals, row):
                bucket[event + "_count"] += 1
                bucket[event + "_samples"] += first[1]
            if event in ("sent", "expired"):
                key = event + "_max_wait_ms"
                row[key] = max(row[key], age)

    for event, seg, ts in OSC.findall(console):
        seg, ts = int(seg), int(ts)
        minute(ts)[event + "_events"] += 1
        osc[seg][event].append(ts)
    ambiguous_osc = 0
    for events in osc.values():
        if not events.get("osc_sent"):
            continue
        queued = events.get("osc_queued", [])
        sent = events["osc_sent"]
        if len(queued) != 1 or len(sent) != 1 or sent[0] < queued[0]:
            ambiguous_osc += 1
            continue
        row = minute(sent[0])
        row["osc_max_single_segment_wait_ms"] = max(row["osc_max_single_segment_wait_ms"], sent[0] - queued[0])
    return dict(duration_s=wall/1000, max_replay_lag_ms=max_lag, input_samples=total,
                audio_segments=len(flows), incomplete_segments=sorted(incomplete),
                ambiguous_osc_wait_segments=ambiguous_osc,
                minutes={i + 1: dict(row) for i, row in sorted(minutes.items())}, totals=dict(totals))


def delivery_issues(console, outcomes, udp=None):
    """Return observed failures independently of the PC process exit code."""
    issues = []
    totals = outcomes["totals"]
    for event in sorted(TERMINALS - COMPLETE):
        if count := totals.get(event + "_count", 0):
            issues.append(f"audio_{event}:{count}")
    if outcomes["incomplete_segments"]:
        issues.append(f"audio_incomplete:{len(outcomes['incomplete_segments'])}")

    osc_events = defaultdict(list)
    for event, segment, _ in OSC.findall(console):
        osc_events[event].append(segment)
    for event in ("osc_dropped", "osc_send_failed"):
        if osc_events[event]:
            issues.append(f"{event}:{len(osc_events[event])}")
    unfinished = set(osc_events["osc_queued"]) - set(osc_events["osc_sent"] + osc_events["osc_dropped"]
                                                    + osc_events["osc_send_failed"])
    if unfinished:
        issues.append(f"osc_segments_without_outcome:{len(unfinished)}")
    if pending := sum(map(int, re.findall(r"WAV mode exited with (\d+) queued message\(s\) still pending", console))):
        issues.append(f"osc_pending_at_exit:{pending}")
    if udp is not None:
        if udp["text"] != len(osc_events["osc_sent"]):
            issues.append("osc_udp_text_count_mismatch")
        if udp["malformed"]:
            issues.append(f"osc_udp_malformed:{udp['malformed']}")
    return issues


def non_target_evaluated_samples(console, outcome, expected_input_samples):
    """Check FireRed coverage and pacing before using a replay as exposure."""
    total, rate, wall_ms, max_lag_ms, start = map(int, REPLAY.search(console).groups())
    checkpoints = [tuple(map(int, point)) for point in PROGRESS.findall(console)]
    _, tail_stamp = checkpoints[-1]
    if total != expected_input_samples or outcome["input_samples"] != total:
        raise ValueError("Non-target replay sample count differs from frozen WAV")
    if (max_lag_ms > 250 or wall_ms - total * 1000 // rate > 250 or tail_stamp > start + wall_ms + 1
            or any(stamp - start - count * 1000 // rate > 250 for count, stamp in checkpoints)):
        raise ValueError("Non-target replay pacing could not be verified")
    if len(AUDIO.findall(console)) != console.count("[AudioFlow] event="):
        raise ValueError("Incomplete non-target audio trace")
    evaluated = re.findall(r"^\[Replay\] firered_evaluated_samples=(\d+)$", console, re.MULTILINE)
    # The first two 160-sample steps warm the 400-sample FireRed window.
    expected_coverage = total - total % 160 - 320
    if expected_coverage <= 0 or evaluated != [str(expected_coverage)]:
        raise ValueError("Non-target FireRed evaluation was incomplete")
    return expected_coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("console", type=Path)
    args = parser.parse_args()
    result = summarize(args.console.read_text(encoding="utf-8", errors="strict"))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
