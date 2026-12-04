"""Project Android queue timestamps into bounded Windows QPC intervals."""

import argparse
from bisect import bisect_left
from hashlib import sha256
import json
from pathlib import Path

from pv_next_clock_probe import clock_sample
from pv_next_eval import clean, require


PPB = 1_000_000_000


def overlap(left, right):
    result = max(left[0], right[0]), min(left[1], right[1])
    require(result[0] <= result[1], "Clock bounds disagree under the declared skew")
    return result


def expand(interval, allowance):
    return interval[0] - allowance, interval[1] + allowance


def anchors(clock, skew, max_gap):
    require(clock.get("pc_clock") == "QueryPerformanceCounter()"
            and clock.get("android_clock") == "libc++ steady_clock bracketed by CLOCK_MONOTONIC"
            and clean(clock.get("boot_id")), "Unsupported clock source or missing Android boot identity")
    points, bounds = [], []
    boot_interval = None
    previous_pc = 0
    batches = clock["batches"]
    require(isinstance(batches, list) and batches and all(isinstance(batch, list) and batch for batch in batches),
            "Missing clock probe batches")
    for batch in batches:
        for row in batch:
            android, before, after = (row[key] for key in ("android_steady_ns", "pc_before_ns", "pc_after_ns"))
            request = len(points) + 1
            raw_keys = ("request", "android_before_ns", "android_steady_ns", "android_after_ns",
                        "android_boottime_ns", "android_monotonic_after_boottime_ns")
            raw = " ".join(str(row[key]) for key in raw_keys)
            require(clock_sample(request, raw, before, after) == row, "Clock probe fields disagree with the raw bracket")
            boot_lower = row["android_boottime_minus_monotonic_lower_ns"]
            boot_upper = row["android_boottime_minus_monotonic_upper_ns"]
            require(all(type(value) is int for value in (android, before, after, boot_lower, boot_upper))
                    and 0 <= boot_lower <= boot_upper and previous_pc <= before < after
                    and android > 0 and (not points or points[-1] < android),
                    "Clock probes are malformed or not in acquisition order")
            previous_pc = after
            boot_interval = overlap(boot_interval, (boot_lower, boot_upper)) if boot_interval else (boot_lower, boot_upper)
            # Keep offset and drift in billionths of a nanosecond until final projection.
            offset = (before - android) * PPB, (after - android) * PPB
            if points:
                step = android - points[-1]
                require(step <= max_gap, "Clock probes leave a gap beyond the declared limit")
                offset = overlap(offset, expand(bounds[-1], step * skew))
            points.append(android)
            bounds.append(offset)
    require(len(points) >= 2, "At least two clock probes must bracket the observations")
    for index in range(len(points) - 2, -1, -1):
        step = points[index + 1] - points[index]
        bounds[index] = overlap(bounds[index], expand(bounds[index + 1], step * skew))
    return points, bounds, boot_interval


def map_event(tick, points, bounds, skew):
    require(type(tick) is int and points[0] <= tick <= points[-1], "Android event lies outside the clock probes")
    index = bisect_left(points, tick)
    if points[index] == tick:
        lower, upper = bounds[index]
    else:
        lower, upper = overlap(expand(bounds[index - 1], (tick - points[index - 1]) * skew),
                               expand(bounds[index], (points[index] - tick) * skew))
    return tick + lower // PPB, tick - (-upper // PPB)


def reconcile(pc, android, clock, policy):
    skew, gap, max_width = (policy[key] for key in (
        "maximum_relative_skew_ppb", "maximum_anchor_gap_ns", "maximum_event_width_ns"))
    require(all(type(limit) is int and limit > 0 for limit in (skew, gap, max_width))
            and skew < PPB, "Invalid timing bounds")
    require(pc.get("clock") == "windows_qpc_ns" and android.get("clock") == "android_steady_monotonic_ns",
            "Unexpected queue ledger timebase")
    require(type(android.get("pid")) is int and android["pid"] > 0
            and type(android.get("run_us")) is int and android["run_us"] > 0, "Missing Android queue run identity")
    points, bounds, boot = anchors(clock, skew, gap)
    host_before = clock["batches"][0][0]["pc_after_ns"]
    host_after = clock["batches"][-1][-1]["pc_before_ns"]
    host = pc["queue_events"]
    frequency = pc.get("qpc_frequency_hz")
    require(type(frequency) is int and frequency > 0, "Missing PC QPC frequency")
    device = []
    for row in host:
        require(row["queue"] in {"pc_audio_samples", "pc_text_fragments"} and type(row["ns"]) is int
                and type(row["qpc_ticks"]) is int and row["ns"] == row["qpc_ticks"] * PPB // frequency
                and host_before <= row["ns"] <= host_after, "PC queue event lies outside the clock probes")
    run = android["run_us"]
    prefix = f"{android['pid']}:{run}:"
    previous_sequence = 0
    for row in android["queue_events"]:
        require(row["queue"] == "android_audio_jobs" and isinstance(row["id"], str) and row["id"].startswith(prefix)
                and type(row["ns"]) is int and row["ns"] >= run * 1000
                and type(row["sequence"]) is int and row["sequence"] > previous_sequence,
                "Android queue event does not belong to the declared run or order")
        previous_sequence = row["sequence"]
        low, high = map_event(row["ns"], points, bounds, skew)
        device.append(dict(row, pc_qpc_lower_ns=low, pc_qpc_upper_ns=high))
    require(host and device, "Both sides need actual queue events")
    widest = max(row["pc_qpc_upper_ns"] - row["pc_qpc_lower_ns"] for row in device)
    return dict(scope="paired interval analysis; source pairing and skew require external evidence",
                clock="windows_qpc_ns", clock_probe_boot_id=clock["boot_id"], android_pid=android["pid"],
                android_run_us=android["run_us"], policy=policy, anchor_count=len(points),
                pc_capture_ok=pc.get("capture_ok"),
                common_observed_boottime_offset_ns=boot, maximum_observed_event_width_ns=widest,
                within_width_limit=widest <= max_width, pc_queue_events=host, android_queue_events=device)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pc", "android", "clock", "policy", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    data = {name: getattr(args, name).read_bytes() for name in ("pc", "android", "clock", "policy")}
    result = reconcile(**{name: json.loads(raw) for name, raw in data.items()})
    result["inputs_sha256"] = {name: sha256(raw).hexdigest() for name, raw in data.items()}
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
