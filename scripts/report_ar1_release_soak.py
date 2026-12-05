"""Verify a foreground soak receipt and summarize its measured resources."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import wave

from verify_ar1_release_short import (
    BASE, CAPACITY_FRAMES, CAPACITY_SHA256, ENGINE, FIXTURE, SERVICE, has_fallback_route,
)
from verify_ar1_release_soak import PACKAGE, VOTE_MESSAGES, check_short_cases, read_json, parse_resource_sample, visible_foreground


THERMAL_DECISION = re.compile(
    r"HTP decision: thermal=(-?\d+) reason=([a-z_]+) vote=([a-z_]+) polling_us=(-?\d+)"
)


def request_trace(log, pid):
    pattern = re.compile(r"^(\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}) +([0-9]+) +([0-9]+) [A-Z] ([^:]+): (.*)$")
    active = {}
    samples = []
    votes = []
    decisions = []
    for line in log.splitlines():
        match = pattern.match(line)
        if not match:
            continue
        stamp, process, worker, tag, message = match.groups()
        if int(process) != pid:
            continue
        if tag == "STT_Native" and message.startswith("Audio cb:"):
            segment = re.search(r"\bsegment=(\d+)$", message)
            active[worker] = {"callback": stamp, "segment": int(segment[1]) if segment else None}
        elif worker in active:
            record = active[worker]
            if tag == "Qwen3Ar1" and message == "AR1 trace: request start":
                record["start"] = stamp
            elif tag == "Qwen3Ar1" and message == "AR1 trace: first head complete":
                record["head"] = stamp
            elif tag == "Qwen3Ar1" and message in VOTE_MESSAGES:
                record.setdefault("votes", []).append((stamp, VOTE_MESSAGES[message]))
            elif tag == "Qwen3Ar1" and message.startswith("HTP decision:"):
                record.setdefault("decisions", []).append((stamp, THERMAL_DECISION.fullmatch(message)))
            elif tag == "STT_Native" and message.startswith(("Recognize OK ", "Recognize failed ")):
                del active[worker]
                if not message.startswith("Recognize OK "):
                    continue
                request_votes = record.get("votes", [])
                if len(request_votes) == 1 and "start" in record:
                    when, outcome = request_votes[0]
                    if record["callback"] <= record["start"] <= when <= stamp:
                        votes.append((record["segment"], outcome))
                if {"start", "head"} <= record.keys():
                    cb, start, head, end = (datetime.strptime("2000-"+value, "%Y-%m-%d %H:%M:%S.%f")
                                           for value in (record["callback"], record["start"], record["head"], stamp))
                    if cb <= start <= head <= end:
                        samples.append((record["segment"], (head-cb).total_seconds()*1000))
                        native = record.get("decisions", [])
                        if len(native) == 1:
                            when, decision = native[0]
                            if decision and record["start"] <= when <= record["head"]:
                                thermal, reason, vote, polling = decision.groups()
                                legacy = {"turbo": "turbo_polling" if polling == "9999" else "turbo_no_polling",
                                          "nominal": "nominal_accepted", "nominal_rejected": "nominal_rejected"}
                                outcomes = [outcome for _, outcome in request_votes]
                                expected = [legacy[vote]] if vote in legacy else []
                                if ((vote == "none" or vote in legacy) and outcomes == expected
                                        and all(record["start"] <= stamp <= when for stamp, _ in request_votes)):
                                    decisions.append((record["segment"], int(thermal), reason, vote, int(polling)))
    return samples, votes, decisions


def natural_downshifts(segments, decisions):
    rows = {}
    for segment, *decision in decisions:
        if segment in rows or segment not in segments:
            raise ValueError("Native thermal decisions contain duplicate or unknown segments")
        rows[segment] = decision
    transitions = []
    previous = None
    for segment in segments:
        current = rows.get(segment)
        if previous and current:
            earlier, before, reason, vote, polling = previous
            after, cause, accepted, after_polling = current
            cool_turbo = (before in (0, 1) and vote == "turbo"
                          and (reason, polling) in (("thermal_state", 9999), ("polling_disabled", 0)))
            if cool_turbo and 2 <= after <= 6 and (cause, accepted, after_polling) == ("thermal_state", "nominal", 0):
                transitions.append(dict(from_segment=earlier, to_segment=segment, thermal_before=before,
                                        thermal_after=after, turbo_polling_us=polling))
        previous = (segment, *current) if current else None
    return transitions


def require_resource_endpoints(timeline, first_request, final_response, stop):
    if len(timeline) >= 2:
        first, last = timeline[0], timeline[-1]
        if (first["phase"] == "start" and last["phase"] == "after-final-request"
                and first.get("file") and last.get("file") and first["file"] != last["file"]
                and 0 <= first["elapsed_s"] <= first["finished_s"] <= first_request
                and final_response <= last["elapsed_s"] <= last["finished_s"] <= stop):
            return
    raise ValueError("Missing process resource readings bracketing the complete request tape")


def measure(run, short, cpu_hz, require_current_evidence=False):
    summary = read_json(run / "summary.json")
    artifact = read_json(run / "artifact.json")
    short_artifact = read_json(short / "artifact.json")
    short_receipt = read_json(short / "receipts.json")
    if not (short_receipt["pass"] and f"/{PACKAGE}-" in short_artifact["device_apk"]
            and artifact["device"] == short_artifact["device"]
            and artifact["apk_sha256"] == artifact["installed_apk_sha256"] == short_artifact["sha256"]
            and artifact["source_short_test"] == short.name
            and summary["graceful_stop"] and "failure" not in summary
            and not summary.get("cleanup_errors")
            and summary["end_request_at_s"] >= 1800):
        raise ValueError("APK provenance, duration, STOP or cleanup did not pass")
    rows = [json.loads(line) for line in (run / "responses.jsonl").read_text(encoding="utf-8").splitlines()]
    if len(rows) != summary["requests"] or len(rows) < 2 or rows[-1]["elapsed_s"] != summary["end_request_at_s"]:
        raise ValueError("The request tape and lifecycle summary disagree")
    recorded = "final_request_started_at_s" in summary
    previous_end = 0
    for row in rows:
        end, latency = row["elapsed_s"], row["response_ms"]
        if ("request_at_s" in row) != recorded:
            raise ValueError("Missing or inconsistent request start evidence")
        # Older runners sampled latency just after end, giving a lower bound on start.
        start = row.get("request_at_s", end - latency / 1000)
        if not (previous_end <= start < end and math.isfinite(end) and latency > 0):
            raise ValueError("Invalid request interval")
        if recorded and not math.isclose((end - start) * 1000, latency, abs_tol=0.001):
            raise ValueError("Request start and latency disagree")
        previous_end = end
    if ((recorded and summary["final_request_started_at_s"] != start)
            or start < 1800 or not end <= summary["stop_request_at_s"] < math.inf
            or not 0 <= summary["stop_confirmation_ms"] <= 30_000):
        raise ValueError("The final request or STOP missed its acceptance window")
    if len({row["text"] for row in rows}) != 1:
        raise ValueError("Recognition changed during the soak")
    segment_base = artifact.get("request_segment_base")
    segments = [row["segment"] for row in rows]
    expected_segments = ([segments[0]] * len(rows) if segment_base is None
                         else [(segment_base + i) % (1 << 32) for i in range(len(rows))])
    if segments != expected_segments:
        raise ValueError("The response segment tape does not match the request sequence")
    baseline, = [r for r in short_receipt["receipts"] if r.get("case") == "baseline"]
    if baseline["text"] != rows[0]["text"]:
        raise ValueError("Recognition differs from the same-APK short test")
    stop_log = (run / "stop.log").read_text(encoding="utf-8")
    if not all(marker in stop_log for marker in ("Engine thread stopped", "PocketVoice foreground service stopped")):
        raise ValueError("Missing normal engine or service STOP evidence")
    text = rows[0]["text"].encode("utf-8")
    response_fixture = str(len(text)).encode("ascii") + b"\n" + text + b"\n"
    if hashlib.sha256(response_fixture).hexdigest() != artifact["response_sha256"]:
        raise ValueError("Observed text does not match the confirmed response fixture")
    latencies = [row["response_ms"] for row in rows]
    thermal = [tuple(map(int, re.findall(r"-?\d+", row["thermal"]))) for row in rows]
    states, temperatures = zip(*thermal, strict=True)
    report = dict(apk_sha256=artifact["apk_sha256"], requests=len(rows), end_s=rows[-1]["elapsed_s"],
                  final_request_start_lower_bound_s=start, request_start_recorded=recorded,
                  stop_confirmation_ms=summary["stop_confirmation_ms"], pid=summary["pid"],
                  latency_ms_p50=statistics.median(latencies),
                  latency_ms_p95=statistics.quantiles(latencies, n=100, method="inclusive")[94],
                  thermal_states=sorted(set(states)), battery_c_min_max=[min(temperatures)/10, max(temperatures)/10])
    pauses = run / "foreground-events.log"
    if pauses.is_file() and pauses.read_text(encoding="utf-8-sig").strip():
        raise ValueError("Validation Activity was paused during the measurement")
    if require_current_evidence or "foreground_after_final" in summary or any("foreground_before" in row for row in rows):
        snapshots = [row.get("foreground_before", {}) for row in rows] + [summary.get("foreground_after_final", {})]
        identity = (summary["pid"], summary["process_start_ticks"])
        if (not pauses.is_file() or any(not visible_foreground(point)
                or (point.get("pid"), point.get("process_start_ticks")) != identity for point in snapshots)):
            raise ValueError("Missing or inconsistent foreground evidence for the soak")
        report["foreground"] = dict(request_checks=len(rows), final_check=True, observed_pauses=0)
    thermal_brackets = {}
    if any("thermal_before" in row for row in rows):
        for row, after in zip(rows, states, strict=True):
            before = re.fullmatch(r"\s*Thermal Status: (\d+)\s*", row.get("thermal_before", ""))
            if before:
                thermal_brackets[row["segment"]] = f"{before[1]}->{after}"
        report["android_thermal_brackets"] = dict(samples=len(thermal_brackets), requests=len(rows),
                                                  transitions=dict(Counter(thermal_brackets.values())))

    launch = summary.get("launch_to_ready_ms")
    if launch is not None:
        if (not 0 < launch < math.inf
                or "Recognizer backend: qwen3_asr_ar1_qnn" not in (run / "startup.log").read_text(encoding="utf-8")):
            raise ValueError("Invalid APK startup timing evidence")
        report["launch_to_ready_ms"] = launch
    traces = [(name, *request_trace((run / name).read_text(encoding="utf-8"), summary["pid"]))
              for name in ("head-trace.log", "lifecycle.log") if (run / name).is_file()]
    if traces:
        source, head_samples, _, _ = max(traces, key=lambda trace: len(trace[1]))
        marks = [elapsed for _, elapsed in head_samples]
        if len(marks) > len(rows):
            raise ValueError("More completed Head samples than soak requests")
        report["audio_callback_to_first_head"] = dict(source=source, samples=len(marks), requests=len(rows),
            p50_ms=statistics.median(marks) if marks else None,
            p95_ms=statistics.quantiles(marks, n=100, method="inclusive")[94] if len(marks)>1 else None)
        vote_source, _, votes, _ = max(traces, key=lambda trace: len(trace[2]))
        if len(votes) > len(rows):
            raise ValueError("More validated HTP votes than soak requests")
        report["htp_votes"] = dict(source=vote_source, samples=len(votes), requests=len(rows),
                                   outcomes=dict(Counter(outcome for _, outcome in votes)))
        if segment_base is not None:
            observed = dict(votes)
            if len(observed) != len(votes) or not observed.keys() <= set(segments):
                raise ValueError("The HTP vote log has duplicate or unknown request segments")
            paired = Counter(f"{thermal_brackets[segment]}: {outcome}"
                             for segment, outcome in observed.items() if segment in thermal_brackets)
            report["htp_votes"]["by_thermal_bracket"] = dict(paired)
            decision_source, _, _, decisions = max(traces, key=lambda trace: len(trace[3]))
            report["native_htp_thermal"] = dict(
                source=decision_source, samples=len(decisions), requests=len(rows),
                reasons=dict(Counter(reason for _, _, reason, _, _ in decisions)),
                natural_downshifts=natural_downshifts(segments, decisions))
            if artifact.get("polling_mode") == "default":
                if ({decision[0] for decision in decisions} != set(segments)
                        or any(reason != "thermal_state" or
                               (vote, polling) != (("turbo", 9999) if thermal in (0, 1) else ("nominal", 0))
                               for _, thermal, reason, vote, polling in decisions)):
                    raise ValueError("Missing or inconsistent evidence for the default polling policy")
    if segment_base is not None:
        confirmed = set()
        for _, heads, _, _ in traces:
            logged = {segment for segment, _ in heads}
            if len(logged) != len(heads) or not logged <= set(segments):
                raise ValueError("The Head trace has duplicate or unknown request segments")
            confirmed.update(logged)
        report["htp_inference"] = dict(confirmed_requests=len(confirmed), requests=len(segments))
        if require_current_evidence and confirmed != set(segments):
            raise ValueError(f"Missing fresh HTP inference for {len(segments) - len(confirmed)} soak requests")
    if summary.get("head_trace_errors"):
        report["head_trace_errors"] = summary["head_trace_errors"]
    if "polling_mode" in artifact:
        report["polling_mode"] = artifact["polling_mode"]

    samples = []
    if require_current_evidence or "cleanup_verified" in summary:
        if summary.get("cleanup_verified") is not True:
            raise ValueError("Missing verified device cleanup after the soak")
        require_resource_endpoints(summary.get("resource_samples", []), rows[0]["request_at_s"],
                                   rows[-1]["elapsed_s"], summary["stop_request_at_s"])
        report["cleanup_verified"] = True
    if "resource_samples" in summary:
        timeline = summary["resource_samples"]
        for entry in timeline:
            if "file" in entry:
                path = run / entry["file"]
                samples.append(dict(file=path.name, **parse_resource_sample(
                    path.read_text(encoding="utf-8"), summary["pid"], summary["process_start_ticks"])))
        report["resource_sampling"] = timeline
        if cpu_hz and "cpu_hz" in summary and summary["cpu_hz"] != cpu_hz:
            raise ValueError("Supplied CPU tick rate differs from the device measurement")
        cpu_hz = summary.get("cpu_hz", cpu_hz)
    else:
        snapshots = sorted(run.glob("resources-*.txt"), key=lambda path:
                           0 if path.stem == "resources-near-start" else int(path.stem.removeprefix("resources-")))
        for path in snapshots:
            samples.append(dict(file=path.name, **parse_resource_sample(
                path.read_text(encoding="utf-8-sig"), summary["pid"], summary["process_start_ticks"])))
    if samples:
        report["resources"] = dict(samples=samples, rss_hwm_kib=max(s["rss_hwm_kib"] for s in samples),
                                   sampled_max_pss_kib=max(s["pss_kib"] for s in samples))
    if len(samples) > 1:
        first, last = samples[0], samples[-1]
        report["resources"].update(
            cpu_user_ticks=last["user_ticks"]-first["user_ticks"],
            cpu_system_ticks=last["system_ticks"]-first["system_ticks"],
            battery_percent_start_end=[first["battery_percent"],last["battery_percent"]],
            charge_uah_start_end=[first["charge_uah"],last["charge_uah"]])
        if min(report["resources"]["cpu_user_ticks"], report["resources"]["cpu_system_ticks"]) < 0:
            raise ValueError("Process CPU counters decreased across samples")
        if cpu_hz:
            report["resources"].update(cpu_hz=cpu_hz,
                cpu_user_sampled_s=report["resources"]["cpu_user_ticks"]/cpu_hz,
                cpu_system_sampled_s=report["resources"]["cpu_system_ticks"]/cpu_hz)
    return report


def verify_cpu_receipt(short, cpu):
    standard = read_json(short / "artifact.json")
    artifact = read_json(cpu / "artifact.json")
    standard_result = read_json(short / "receipts.json")
    result = read_json(cpu / "receipts.json")
    if (standard.get("mode") != "standard" or artifact.get("mode") != "capacity-cpu-fallback"
            or any((row.get("short_receipt_version"), row.get("bundle_inventory_version")) != (2, 1)
                   for row in (standard, artifact))
            or any(artifact.get(key) != standard[key] for key in ("sha256", "device"))
            or f"/{PACKAGE}-" not in artifact["device_apk"]
            or standard_result.get("pass") is not True or result.get("pass") is not True
            or any(read_json(path / "cleanup.json").get("cleanup_completed") is not True
                   for path in (short, cpu))):
        raise ValueError("CPU fallback receipt lacks matching APK, device or successful cleanup")
    check_short_cases(standard_result["receipts"], 2)
    switched, = [row for row in standard_result["receipts"] if row.get("case") == "after-model-switch"]
    standard_inventory = (short / "bundle-17-sha256.txt").read_text(encoding="utf-8-sig").splitlines()
    cpu_inventory = (cpu / "bundle-17-sha256.txt").read_text(encoding="utf-8-sig").splitlines()
    if not standard_inventory or standard_inventory != cpu_inventory:
        raise ValueError("CPU fallback changed the 1.7B graph bundle")
    reference = Path(__file__).resolve().parents[1] / "research/qwen3-ar1/cpu-fallback-reference.json"
    expected = {f"{digest}  {BASE}qwen3-asr-0.6b/{file}"
                for file, digest in read_json(reference)["model_sha256"].items()}
    inventory = (cpu / "cpu-model-sha256.txt").read_text(encoding="utf-8-sig").splitlines()
    if len(inventory) != len(expected) or set(inventory) != expected:
        raise ValueError("CPU model inventory differs from its frozen reference")
    model, retry, stop = result["receipts"]
    pid = retry["pid"]
    if (model != dict(model_path=BASE + "ar1-17", pid=pid, backend="Recognizer backend: qwen3_asr_ar1_qnn")
            or (retry["case"], retry["completed_heads"], retry["fixture_sha256"], retry["same_connection"])
               != ("context-capacity-cpu-fallback", 4, CAPACITY_SHA256, True)
            or stop != dict(intentional_stop=[ENGINE, SERVICE], listener="closed")):
        raise ValueError("Incomplete CPU fallback, AR1 startup or STOP evidence")
    log = (cpu / "app.log").read_text(encoding="utf-8-sig")
    with wave.open(str(FIXTURE), "rb") as audio:
        normal_frames = audio.getnframes()
    for key, segment, frames in (("baseline", 401, normal_frames), ("cpu", 411, CAPACITY_FRAMES),
                                 ("recovery", 412, normal_frames)):
        response = retry[key]
        output = response["text"]
        if (response["segment"] != segment or not output.strip() or len(output.encode("utf-8")) != response["text_bytes"]
                or (key != "cpu" and output != switched["text"])
                or not has_fallback_route(log, pid, segment, frames, key == "cpu")):
            raise ValueError(f"Invalid CPU fallback or recovery evidence at segment {segment}")
    return dict(apk_sha256=artifact["sha256"], device=artifact["device"], pid=pid, segments=[401, 411, 412],
                completed_heads=4, cpu_assets=len(expected), cleanup_completed=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("short", type=Path)
    parser.add_argument("--cpu-hz", type=int, help="Clock ticks/second for archives without a measured rate")
    parser.add_argument("--require-current-evidence", action="store_true",
                        help="Require verified cleanup and process readings bracketing the request tape")
    parser.add_argument("--cpu-receipt", type=Path,
                        help="Also verify the separately collected CPU fallback receipt for this APK")
    args = parser.parse_args()
    if args.cpu_hz is not None and args.cpu_hz < 1:
        parser.error("CPU clock ticks must be positive")
    report = measure(args.run, args.short, args.cpu_hz, args.require_current_evidence or args.cpu_receipt is not None)
    if args.cpu_receipt:
        report["cpu_fallback"] = verify_cpu_receipt(args.short, args.cpu_receipt)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
