"""Check a physical direct-engine replay against its frozen request plan."""
import argparse
from hashlib import file_digest
import json
import math
from pathlib import Path

from pv_next_eval import require


NS_PER_SAMPLE = 62_500


def fields(line):
    pairs = [word.split("=", maxsplit=1) for word in line.split()]
    require(all(len(pair) == 2 for pair in pairs), "Malformed replay observation")
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate replay observation field")
    return result


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values) * fraction) - 1] if values else None


def summarize_requests(plan, requests):
    requests = [line for line in requests if not line.lstrip().startswith("# LIBNATIVE:")]
    duration_samples = int(plan[0])
    windows = [tuple(map(int, line.split())) for line in plan[1:]]
    require(len(requests) >= 2, "Missing process identity or initialized backend")
    identity, ready = map(fields, requests[:2])
    require(int(identity["pid"]) > 0 and int(identity["planned_samples"]) == duration_samples
            and int(identity["planned_requests"]) == len(windows), "Process was started with a different plan")
    require(ready["backend"] == "sensevoice_qnn" and int(ready["init_ns"]) > 0, "Missing QNN initialization")
    origin = int(ready["origin_ns"])
    terminal = fields(requests[-1]) if requests[-1].startswith("complete=") else None
    records = requests[2:-1] if terminal is not None else requests[2:]
    require(len(records) <= len(windows), "Unexpected request count")
    lags, decode, peaks = [], [], []
    nonempty, failures = 0, 0
    previous_finish = origin
    for index, (line, window) in enumerate(zip(records, windows)):
        row = fields(line)
        require(int(row["request"]) == index and tuple(map(int, (row["begin"], row["end"]))) == window,
                "A request is missing, duplicated, reordered or has replaced PCM bounds")
        planned = origin + window[1] * NS_PER_SAMPLE
        start, finish, peak = (int(row[key]) for key in ("start_ns", "finish_ns", "peak_rss_kib"))
        require(int(row["deadline_ns"]) == planned and start >= max(planned, previous_finish) and finish >= start,
                "Invalid request pacing or overlapping engine calls")
        require(peak > 0 and (not peaks or peak >= peaks[-1]), "Peak RSS counter went backwards")
        ok, text = int(row["ok"]), int(row["nonempty"])
        require(ok in {0, 1} and 0 <= text <= ok, "Invalid decode result flag")
        failures += 1 - ok
        nonempty += text
        lags.append(start - planned)
        decode.append(finish - start)
        peaks.append(peak)
        previous_finish = finish

    expected_ns = duration_samples * NS_PER_SAMPLE
    elapsed = int(terminal["elapsed_ns"]) if terminal is not None else None
    if terminal is not None:
        require(int(terminal["complete"]) == len(records) == len(windows)
                and int(terminal["failures"]) == failures and int(terminal["nonempty"]) == nonempty
                and elapsed >= max(expected_ns, previous_finish - origin), "Terminal counts or elapsed time disagree")
    return dict(pid=int(identity["pid"]), origin_ns=origin, planned_requests=len(windows), terminal_requests=len(records),
                failures=failures, nonempty=nonempty, init_ns=int(ready["init_ns"]), elapsed_ns=elapsed,
                observed_through_sample=windows[len(records) - 1][1] if records else 0,
                dispatched_samples=sum(end - begin for begin, end in windows[:len(records)]),
                observed_to_last_terminal_ns=previous_finish - origin,
                planned_ns=expected_ns, p95_start_lag_ns=percentile(lags, 0.95),
                max_start_lag_ns=max(lags, default=None), p95_decode_ns=percentile(decode, 0.95),
                max_decode_ns=max(decode, default=None), peak_rss_kib=max(peaks, default=None))


def summarize_resources(lines, pid, origin_ns=None, elapsed_ns=None):
    values = [fields(line) for line in lines if line.startswith("uptime=")]
    require(values and all(row["pid"] in {"", str(pid)} for row in values), "Resource sample process mismatch")
    uptime = [float(row["uptime"]) for row in values]
    deltas = [right - left for left, right in zip(uptime, uptime[1:])]
    require(all(math.isfinite(time) and time >= 0 for time in uptime) and all(gap > 0 for gap in deltas),
            "Resource sampling clock is invalid")
    pss = [int(row["pss_kib"]) for row in values if row["pss_kib"].isdecimal()]
    battery = [int(row["battery_pct"]) for row in values if row["battery_pct"].isdecimal()]
    heat = [int(row["temp_deci_c"]) for row in values if row["temp_deci_c"].isdecimal()]
    thermal = [int(row["thermal"]) for row in values if row["thermal"].isdecimal()]
    active = [time for time, row in zip(uptime, values, strict=True)
              if row["pid"] == str(pid) and row["rss_kib"].isdecimal()]
    coverage = None
    if origin_ns is not None and elapsed_ns is not None and active:
        origin = origin_ns / 1_000_000_000
        finish = (origin_ns + elapsed_ns) / 1_000_000_000
        coverage = max([max(0, active[0] - origin), max(0, finish - active[-1]),
                        *(b - a for a, b in zip(active, active[1:]))])
    return dict(count=len(values), elapsed_s=uptime[-1] - uptime[0], max_gap_s=max(deltas, default=None),
                max_active_rss_gap_s=coverage,
                peak_pss_kib=max(pss, default=None), peak_thermal_status=max(thermal, default=None),
                initial_battery_pct=battery[0] if battery else None, final_battery_pct=battery[-1] if battery else None,
                peak_temp_deci_c=max(heat, default=None), wakefulness=sorted({row["wakefulness"] for row in values}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--anchor", type=Path, required=True)
    args = parser.parse_args()
    plan_path = args.inputs / "windows.txt"
    frozen = json.loads((args.inputs / "plan.json").read_text())
    anchor = json.loads(args.anchor.read_text())
    with plan_path.open("rb") as stream:
        plan_sha = file_digest(stream, "sha256").hexdigest()
    with (args.inputs / "input.s16le").open("rb") as stream:
        pcm_sha = file_digest(stream, "sha256").hexdigest()
    mode = frozen["samples"] // (60 * 16000)
    device = anchor["verified_device_files"]
    require(plan_sha == frozen["plan_sha256"] == device[f"windows-{mode}.txt"]
            and pcm_sha == frozen["input_sha256"] == device[f"input-{mode}.s16le"],
            "Device plan or input identity changed")
    requests = summarize_requests(plan_path.read_text().splitlines(),
                                  (args.run / "requests.log").read_text().splitlines())
    require(requests["planned_requests"] == frozen["request_count"]
            and requests["planned_ns"] == frozen["samples"] * NS_PER_SAMPLE,
            "Frozen plan metadata differs from the actual plan")
    exit_code = int((args.run / "exit.txt").read_text())
    host_exit = json.loads((args.run / "host-exit.json").read_text())["exit_code"]
    require(exit_code == host_exit, "Device and host exit codes disagree")
    measured = requests["elapsed_ns"]
    resources = summarize_resources((args.run / "resources.log").read_text().splitlines(), requests["pid"],
                                    requests["origin_ns"],
                                    measured if measured is not None else requests["observed_to_last_terminal_ns"])
    resources["active_window"] = "completed_replay" if measured is not None else "observed_prefix"
    completed = (exit_code == 0 and measured is not None and requests["failures"] == 0
                 and requests["nonempty"] > 0 and measured * 100 <= requests["planned_ns"] * 101)
    cleaned = anchor.get("cleaned_owned_scratch")
    if cleaned is not None:
        require(cleaned is True and anchor["daily_apk_after"] == anchor["daily_apk_before"],
                "Owned device scratch or daily package identity was not preserved")
    stop_path = args.run / "stop-reason.txt"
    stop_reason = stop_path.read_text().strip() if stop_path.is_file() else None
    print(json.dumps(dict(scope="direct_engine_development_replay", complete=completed, exit_code=exit_code,
                          apk_sha256=anchor["apk_sha256"], plan_sha256=plan_sha, requests=requests,
                          resources=resources, stop_reason=stop_reason, cleaned_owned_scratch=cleaned,
                          ordinary_app_acceptance=False), indent=2))


if __name__ == "__main__":
    main()
