"""Verify sustained input, resource caps, and terminal queue accounting for G11."""
import argparse
from collections import Counter
from pathlib import Path

from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import bind_arm, confirmation_inputs, decide, read_json, receipt
from pv_next_eval import clean, load_jsonl, require, valid_hash
from pv_next_response import timestamp


NANOSECONDS = 1_000_000_000
METRICS = {
    "memory": {"pc_peak_working_set_bytes", "android_peak_rss_bytes", "android_pss_bytes"},
    "queues": {"pc_audio_samples", "pc_text_fragments", "android_audio_jobs"},
    "history": {"retained_bytes"},
    "vocabulary": {"active_bytes"},
    "learning_tasks": {"active_tasks"},
}


def nonnegative(value):
    return type(value) is int and value >= 0


def load_coverage(rows, opened, closed, settings):
    rate = 16000
    duty = settings["minimum_voice_duty_ppm"]
    tolerance = settings["maximum_playback_drift_ppm"]
    require(type(duty) is int and 500_000 < duty <= 1_000_000
            and type(tolerance) is int and 0 <= tolerance <= 10_000,
            "Invalid frozen sustained-input requirements")
    mix = settings["minimum_segment_mix_ppm"]
    require(mix.keys() == {"short", "medium", "long"} and all(type(v) is int and v > 0 for v in mix.values())
            and sum(mix.values()) <= 1_000_000, "Freeze a nonempty short, medium and long input mix")
    cursor, played, voiced = opened, 0, 0
    segment_samples = Counter()
    for row in rows:
        stop, samples, speech = (row[key] for key in ("end_ns", "played_samples", "voiced_samples"))
        require(row["start_ns"] == cursor and nonnegative(stop) and cursor < stop <= closed
                and stop - cursor <= 60 * NANOSECONDS and nonnegative(speech) and nonnegative(samples)
                and speech <= samples, "Missing or invalid per-minute workload observation")
        expected = (stop - cursor) * rate
        require(abs(samples * NANOSECONDS - expected) * 1_000_000 <= expected * tolerance,
                "Workload was not delivered at the frozen real-time rate")
        bins = row["segment_samples"]
        require(bins.keys() == mix.keys() and all(nonnegative(v) for v in bins.values())
                and speech <= sum(bins.values()) <= samples, "Missing measured duration-class coverage")
        segment_samples.update(bins)
        cursor, played, voiced = stop, played + samples, voiced + speech
    require(cursor == closed and played > 0 and voiced * 1_000_000 >= played * duty,
            "Missing sustained input or insufficient real speech duty")
    require(all(segment_samples[key] * 1_000_000 >= sum(segment_samples.values()) * minimum
                for key, minimum in mix.items()), "Observed duration mix does not meet the frozen workload")
    return dict(played_samples=played, voiced_samples=voiced, segment_samples=dict(segment_samples))


def resource_coverage(rows, opened, closed, gap, caps, context):
    require(type(gap) is int and gap > 0, "Missing frozen resource sampling cadence")
    peaks = {key: dict.fromkeys(values, 0) for key, values in caps.items()}
    previous = None
    count = 0
    for row in rows:
        tick = timestamp(row["ns"])
        require((tick == opened if previous is None else previous < tick <= previous + gap)
                and tick <= closed, "Resource observations leave an unmeasured interval")
        require(all(row[key] == context[key] for key in ("pc_instance", "android_instance")),
                "A process changed during the sustained run")
        require(row["android_foreground_service"] is True, "Android foreground service was not continuously observed")
        actual = row["measurements"]
        require(actual.keys() == caps.keys(), "Resource observation misses a required category")
        for category, values in actual.items():
            require(values.keys() == caps[category].keys() and all(nonnegative(v) for v in values.values()),
                    "Resource observation misses a fixed metric or contains an invalid value")
            for key, value in values.items():
                peaks[category][key] = max(peaks[category][key], value)
        for key in ("pc_peak_working_set_bytes", "android_peak_rss_bytes"):
            require(0 < actual["memory"][key] == peaks["memory"][key], "Process memory high-water mark decreased")
        require(actual["memory"]["android_pss_bytes"] > 0, "Missing active Android PSS")
        if previous is None:
            require(not any(actual["queues"].values()), "Queue monitoring must begin with a clean session")
        previous, count = tick, count + 1
    require(previous == closed, "Missing final resource observation")
    return peaks, actual["queues"], count


def queue_coverage(rows, opened, closed, limits, final):
    pending, used = {}, set()
    occupancy, peaks, admitted, ages, overruns = (Counter(dict.fromkeys(limits, 0)) for _ in range(5))
    cursor = opened
    for row in rows:
        tick, queue, identifier = timestamp(row["ns"]), row["queue"], row["id"]
        require(cursor <= tick <= closed and queue in limits and clean(identifier),
                "Invalid ordered queue event")
        cursor = tick
        key = queue, identifier
        kind = row["event"]
        if kind == "admitted":
            amount = row["amount"]
            require(key not in used and type(amount) is int and amount > 0
                    and (queue == "pc_audio_samples" or amount == 1), "Invalid or repeated queue admission")
            used.add(key)
            pending[key] = tick, amount
            occupancy[queue] += amount
            admitted[queue] += 1
            peaks[queue] = max(peaks[queue], occupancy[queue])
            continue
        require(kind in {"completed", "expired", "cancelled", "failed"} and key in pending,
                "Queue terminal has no corresponding admission")
        start, amount = pending.pop(key)
        occupancy[queue] -= amount
        age = tick - start
        ages[queue] = max(ages[queue], age)
        overruns[queue] += age > limits[queue]
    require(all(admitted.values()) and dict(occupancy) == final,
            "Unequal terminal queue balance or missing workload on a required queue")
    return dict(peaks=dict(peaks), admitted=dict(admitted), final_pending=dict(occupancy),
                max_age_ns=dict(ages), age_overruns=dict(overruns))


def overload_observation(record, context, settings, limits):
    require(all(record[key] == context[key] for key in ("run_id", "configuration_sha256", "device_id",
                                                       "pc_sha256", "android_sha256")),
            "Overload was not exercised on the same ordinary pair")
    queue, capacity = settings["overload_queue"], settings["overload_capacity_units"]
    require(queue in limits and type(capacity) is int and capacity > 0 and record["queue"] == queue
            and record["capacity_units"] == capacity, "Missing frozen overload calibration")
    offered = record["offered_units"]
    rejected, deferred = (record[key] for key in ("rejected_units", "deferred_units"))
    require(type(offered) is int and offered > capacity and nonnegative(rejected) and nonnegative(deferred)
            and rejected + deferred <= offered and type(record["recovered"]) is bool
            and record["pending_at_close"].keys() == limits.keys()
            and all(nonnegative(value) for value in record["pending_at_close"].values()),
            "Missing valid overload, backpressure or recovery observations")
    return not (rejected + deferred > 0 and record["recovered"] and not any(record["pending_at_close"].values()))


def decide_bounded(gate, policy, policy_sha, evidence, root, result, *,
                   trusted_signers=None, include_custody_statement=False):
    trace = {"gates_sha256": policy_sha}
    prereg, frozen, _, _ = confirmation_inputs(policy_sha, evidence, root, {"trace": trace})
    run = bind_arm("candidate", evidence, prereg, frozen)
    settings, record = prereg["g11"], evidence["resources"]
    caps = gate["required_explicit_caps"]
    require(caps.keys() == METRICS.keys() and all(isinstance(caps[category], dict)
            and caps[category].keys() == keys and all(nonnegative(v) for v in caps[category].values())
            for category, keys in METRICS.items()), "Freeze explicit resource caps in all five categories")
    require(all(v > 0 for category in ("memory", "queues") for v in caps[category].values()),
            "Active memory and queues require positive caps")
    require(gate["continuous_speech_unbounded_backlog_allowed"] is False, "Unsupported sustained backlog rule")
    context, context_sha = read_json(receipt(root, record["context"]))
    require(all(context[key] == run[key] for key in ("run_id", "configuration_sha256"))
            and context["device_kind"] == "physical_arm64" and context["device_id"] == settings["device_id"]
            and context["entrypoint"] == "ordinary_pc_android"
            and all(clean(context[key]) for key in ("pc_instance", "android_instance", "operator_id"))
            and clean(settings["custodian_id"]) and settings["custodian_id"] != context["operator_id"],
            "Sustained evidence does not bind the ordinary physical product")
    require(all(valid_hash(settings[key]) and context[key] == settings[key]
                for key in ("pc_sha256", "android_sha256")), "Sustained run uses a different PC or APK")
    opened, closed = timestamp(context["opened_ns"]), timestamp(context["closed_ns"])
    minimum = {"ordinary": 1800, "continuous": 3600}[settings["mode"]]
    require(closed - opened >= minimum * NANOSECONDS, "Sustained observation window is shorter than required")

    workload = load_coverage(load_jsonl(receipt(root, record["workload"])), opened, closed, settings)
    peaks, final, count = resource_coverage(load_jsonl(receipt(root, record["samples"])), opened, closed,
                                            settings["maximum_sample_gap_ns"], caps, context)
    g05 = next(rule for rule in policy["gates"] if rule["id"] == "G05")
    age_caps = g05["queue_age_caps_seconds"]
    audio, text = (age_caps[key] for key in ("pending_audio", "unsent_text"))
    require(all(type(v) in {int, float} and 0 < v < minimum for v in (audio, text)), "Invalid frozen queue ages")
    limits = dict(pc_audio_samples=audio * NANOSECONDS, android_audio_jobs=audio * NANOSECONDS,
                  pc_text_fragments=text * NANOSECONDS)
    queues = queue_coverage(load_jsonl(receipt(root, record["queue_events"])), opened, closed, limits, final)
    overload, overload_sha = read_json(receipt(root, record["overload"]))
    overload_failed = overload_observation(overload, context, settings, limits)
    for key, value in queues["peaks"].items():
        peaks["queues"][key] = max(value, peaks["queues"][key])
    violations = [f"{category}.{key}" for category, values in peaks.items()
                  for key, value in values.items() if value > caps[category][key]]
    violations.extend(key + ".age" for key, count_ in queues["age_overruns"].items() if count_)
    violations.extend(key + ".pending_at_close" for key, pending in final.items() if pending)
    if overload_failed:
        violations.append("overload_backpressure_or_recovery")

    trace.update(resource_context_sha256=context_sha, overload_sha256=overload_sha, candidate_run_id=run["run_id"],
                 **{key + "_sha256": record[key]["sha256"] for key in ("workload", "samples", "queue_events")})
    statement = dict(gate="G11", scope="ordinary sustained resource and queue accounting",
                     custodian_id=settings["custodian_id"], binding=trace)
    if include_custody_statement:
        result["custody_statement"] = statement
    sealed = trusted_signers is not None and "custody_seal" in record
    if sealed:
        verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g11")
    result["trace"].update(trace)
    result.update(status=("fail" if violations else "pass") if sealed else "undetermined",
                  missing=violations if sealed else ["Independently sealed G11 observations and operator trust anchor"],
                  measurement=dict(custody_seal_verified=sealed, sample_count=count, workload=workload,
                                   resource_peaks=peaks, queue_accounting=queues, violations=violations))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    gate = next(row for row in report["gates"] if row["id"] == "G11")
    if "custody_statement" not in gate:
        parser.exit(1, f"G11 evidence incomplete: {', '.join(gate['missing'])}\n")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(gate["custody_statement"]))


if __name__ == "__main__":
    main()
