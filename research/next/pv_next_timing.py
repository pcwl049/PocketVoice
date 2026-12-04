"""Summarize timing captured in one explicitly paired PocketVoice transport session.

Binding JSON (paths relative to binding): schema_version=1, run_id, android_run_us,
android_connection, android={path, sha256}, host={path, sha256, kind}.
kind is pc_timeline or soak_responses. Only pair logs known to come from one
host process and the declared Android transport connection; hashes freeze the
operator-supplied pairing, they do not prove transport provenance.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re

PC = re.compile(r"\[Timeline\]\s+event=(\w+) segment=(\d+) mono_ms=(\d+)\s*$")
PC_UNCLOCKED_STAGE = re.compile(r"\[Timeline\]\s+event=audio_staged segment=\d+\s*$")
ANDROID = re.compile(
    r"\bPV_TIMING run_us=(\d+) connection=(\d+) segment=(\d+) final=([01]) "
    r"stage=(\w+) mono_us=(\d+) path=(\w+) configured_backend=(\S+)\s*$"
)
PC_METRICS = {
    "pc_roundtrip_ms": ("audio_send_begin", "text_received"),
    "pc_send_to_commit_ms": ("audio_send_begin", "text_committed"),
    "pc_receive_to_commit_ms": ("text_received", "text_committed"),
    "pc_text_to_osc_send_ms": ("text_received", "osc_sent"),
    "pc_commit_to_osc_send_ms": ("text_committed", "osc_sent"),
    "pc_commit_to_first_osc_send_ms": ("text_committed", "osc_first_sent"),
    "pc_commit_to_last_osc_send_ms": ("text_committed", "osc_last_sent"),
    "pc_send_to_osc_send_ms": ("audio_send_begin", "osc_sent"),
}
ANDROID_METRICS = {
    "android_queue_ms": ("network_callback", "worker_start"),
    "android_worker_to_inference_done_ms": ("worker_start", "inference_done"),
    "android_inference_done_to_reply_write_ms": ("inference_done", "reply_write_done"),
    "android_callback_to_reply_write_ms": ("network_callback", "reply_write_done"),
}


def read_log(binding_path, entry):
    data = (binding_path.parent / entry["path"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("input SHA-256 mismatch: " + entry["path"])
    return data.decode("utf-8-sig").splitlines()


def summarize_stages(events, metrics, scale):
    counts = Counter(stage for stage, _ in events)
    timestamps = dict(events)
    durations, invalid_order, missing = {}, [], {}
    for label, (first, last) in metrics.items():
        absent = [stage for stage in (first, last) if counts[stage] == 0]
        if absent:
            missing[label] = absent
        if counts[first] == counts[last] == 1:
            delta = timestamps[last] - timestamps[first]
            if delta < 0:
                invalid_order.append(label)
            else:
                durations[label] = delta / scale
    return {
        "durations_ms": durations, "missing_stages_by_metric": missing,
        "duplicate_stages": sorted(s for s, n in counts.items() if n > 1),
        "invalid_order_metrics": invalid_order, "stages": dict(counts),
    }


def summarize_pc(events):
    osc = [stamp for stage, stamp in events if stage == "osc_sent"]
    if not osc:
        return summarize_stages(events, PC_METRICS, 1)
    metrics = PC_METRICS
    if len(osc) > 1:
        events = [(stage, stamp) for stage, stamp in events if stage != "osc_sent"]
        metrics = {name: bounds for name, bounds in PC_METRICS.items() if "osc_sent" not in bounds}
    result = summarize_stages(events + [("osc_first_sent", osc[0]), ("osc_last_sent", osc[-1])], metrics, 1)
    result["stages"]["osc_sent"] = len(osc)
    if any(b < a for a, b in zip(osc, osc[1:])):
        result["invalid_order_metrics"].append("osc_send_order")
    return result


def analyze(host_lines, android_lines, kind, run_us, connection):
    if kind not in ("pc_timeline", "soak_responses"):
        raise ValueError("unsupported host kind")
    if any(type(n) is not int or n <= 0 for n in (run_us, connection)):
        raise ValueError("Android run and connection must be positive integers")
    host, mobile = defaultdict(list), defaultdict(list)
    details, outside = defaultdict(list), set()
    issues = Counter()
    for line in host_lines:
        if kind == "pc_timeline":
            match = PC.search(line)
            if match is None:
                if PC_UNCLOCKED_STAGE.search(line):
                    issues["unclocked_audio_stage"] += 1
                elif "[Timeline]" in line:
                    issues["malformed_pc_rows"] += 1
                continue
            stage, segment, ts = match.groups()
            if int(segment):
                host[int(segment)].append((stage, int(ts)))
        elif line.strip():
            row = json.loads(line)
            segment, ms = row["segment"], row["response_ms"]
            if (type(segment) is not int or segment <= 0
                    or type(ms) not in (float, int) or not math.isfinite(ms) or ms < 0):
                raise ValueError("invalid soak segment or response_ms")
            host[segment].append(ms)

    for line in android_lines:
        match = ANDROID.search(line)
        if match is None:
            if "PV_TIMING" in line:
                issues["malformed_android_rows"] += 1
            continue
        run, conn, segment, final, stage, ts, path, backend = match.groups()
        run, conn, segment, ts = map(int, (run, conn, segment, ts))
        if not segment or final != "1":
            issues["android_unkeyed_or_nonfinal_rows"] += 1
            continue
        if (run, conn) != (run_us, connection):
            outside.add(segment)
            issues["android_outside_binding_rows"] += 1
            continue
        mobile[segment].append((stage, ts))
        details[segment].append({"stage": stage, "path": path, "configured_backend": backend})

    requests = []
    for segment in sorted(host.keys() | mobile.keys()):
        h = summarize_pc(host[segment]) if kind == "pc_timeline" else {
            "durations_ms": ({"host_soak_response_ms": host[segment][0]} if len(host[segment]) == 1 else {}),
            "duplicate_stages": ["response"] if len(host[segment]) > 1 else [],
            "invalid_order_metrics": [], "stages": {"response": len(host[segment])} if host[segment] else {},
        }
        a = summarize_stages(mobile[segment], ANDROID_METRICS, 1000)
        if not host[segment]:
            status = "host_missing"
        elif not mobile[segment]:
            status = "android_missing"
        elif issues["malformed_pc_rows"] or issues["malformed_android_rows"]:
            status = "untrusted_malformed_log"
        elif (h["duplicate_stages"] or a["duplicate_stages"]
              or sum(n for s, n in a["stages"].items()
                     if s.startswith("no_") or s == "reply_write_done") > 1):
            status = "ambiguous_duplicate"
        elif h["invalid_order_metrics"] or a["invalid_order_metrics"]:
            status = "invalid_order"
        elif ("network_callback" not in a["stages"] or
              (kind == "pc_timeline" and "audio_send_begin" not in h["stages"])):
            status = "missing_request_start"
        elif ("reply_write_done" not in a["stages"] or
              (kind == "pc_timeline" and "text_received" not in h["stages"])):
            status = "missing_successful_reply"
        else:
            status = "joined"
        request = {"segment": segment, "status": status, "host": h, "android": a,
                   "android_stage_details": details[segment]}
        if kind == "pc_timeline":
            request["commit_in_joined_request"] = status == "joined" and "pc_receive_to_commit_ms" in h["durations_ms"]
        requests.append(request)
    return {"coverage": dict(Counter(x["status"] for x in requests)),
            "diagnostics": dict(issues), "android_outside_binding_segments": sorted(outside),
            "requests": requests}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", required=True, type=Path)
    args = parser.parse_args()
    try:
        binding = json.loads(args.binding.read_text(encoding="utf-8-sig"))
        if binding["schema_version"] != 1 or not binding["run_id"]:
            raise ValueError("a version 1 binding with run_id is required")
        result = analyze(read_log(args.binding, binding["host"]),
                         read_log(args.binding, binding["android"]),
                         binding["host"]["kind"], binding["android_run_us"],
                         binding["android_connection"])
        print(json.dumps({"run_id": binding["run_id"], **result}, allow_nan=False))
    except (ValueError, KeyError, TypeError, OverflowError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
