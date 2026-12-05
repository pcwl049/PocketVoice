"""Verify sustained input, resource caps, and terminal queue accounting for G11."""
import argparse
from collections import Counter
from pathlib import Path

from pv_next_android_overload import METHOD as RAW_OVERLOAD, reconcile as android_overload
from pv_next_android_queue import reconcile as android_queue
from pv_next_bounded_resources import METHOD as RAW_RESOURCES, observe as observe_raw_resources
from pv_next_clock_probe import SERIAL
from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import (
    bind_arm, confirmation_inputs, decide, read_json, receipt, receipt_json, receipt_records, receipt_snapshot,
)
from pv_next_eval import clean, load_jsonl, require, valid_hash
from pv_next_pc_queues import reconcile as pc_queues
from pv_next_queue_clock import anchors, map_event, reconcile as align_queues
from pv_next_replay_workload import RATE, verify as verify_replay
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


def resource_coverage(rows, opened, closed, gap, caps, context, *, raw_memory=False):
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
        if not raw_memory:
            require(row["android_foreground_service"] is True, "Missing Android foreground observation")
        actual = row["measurements"]
        require(actual.keys() == caps.keys(), "Resource observation misses a required category")
        for category, values in actual.items():
            require(values.keys() == caps[category].keys() and all(nonnegative(v) for v in values.values()),
                    "Resource observation misses a fixed metric or contains an invalid value")
            for key, value in values.items():
                peaks[category][key] = max(peaks[category][key], value)
        if not raw_memory:
            for key in ("pc_peak_working_set_bytes", "android_peak_rss_bytes"):
                require(0 < actual["memory"][key] == peaks["memory"][key], "Process memory high-water mark decreased")
            require(actual["memory"]["android_pss_bytes"] > 0, "Missing active Android PSS")
        if previous is None:
            require(not any(actual["queues"].values()), "Queue monitoring must begin with a clean session")
        previous, count = tick, count + 1
    require(previous == closed, "Missing final resource observation")
    return peaks, actual["queues"], count


def queue_coverage(rows, opened, closed, limits, final, *, interval_clock=False):
    pending, used = {}, set()
    occupancy, peaks, admitted, ages, overruns = (Counter(dict.fromkeys(limits, 0)) for _ in range(5))
    age_lower, ambiguous = (Counter(dict.fromkeys(limits, 0)) for _ in range(2))
    cursor = opened
    source_ticks = {}
    for row in rows:
        tick, queue, identifier = timestamp(row["ns"]), row["queue"], row["id"]
        require(queue in limits and clean(identifier), "Invalid ordered queue event")
        if interval_clock and queue == "android_audio_jobs":
            low, high = timestamp(row["pc_qpc_lower_ns"]), timestamp(row["pc_qpc_upper_ns"])
        else:
            low = high = tick
        require(opened <= low <= high <= closed, "Queue event lies outside the observation window")
        if interval_clock:
            require(tick >= source_ticks.get(queue, 0), "Queue source clock regressed")
            source_ticks[queue] = tick
        else:
            require(cursor <= tick, "Invalid ordered queue event")
            cursor = tick
        key = queue, identifier
        kind = row["event"]
        if kind == "admitted":
            amount = row["amount"]
            require(key not in used and type(amount) is int and amount > 0
                    and (queue == "pc_audio_samples" or amount == 1), "Invalid or repeated queue admission")
            used.add(key)
            pending[key] = low, high, amount
            occupancy[queue] += amount
            admitted[queue] += 1
            peaks[queue] = max(peaks[queue], occupancy[queue])
            continue
        require(kind in {"completed", "expired", "cancelled", "failed"} and key in pending,
                "Queue terminal has no corresponding admission")
        start_low, start_high, amount = pending.pop(key)
        occupancy[queue] -= amount
        minimum_age, maximum_age = max(0, low - start_high), high - start_low
        require(minimum_age <= maximum_age, "Queue terminal interval precedes its admission")
        age_lower[queue] = max(age_lower[queue], minimum_age)
        ages[queue] = max(ages[queue], maximum_age)
        overruns[queue] += minimum_age > limits[queue]
        ambiguous[queue] += minimum_age <= limits[queue] < maximum_age
    require(all(admitted.values()) and dict(occupancy) == final,
            "Unequal terminal queue balance or missing workload on a required queue")
    report = dict(peaks=dict(peaks), admitted=dict(admitted), final_pending=dict(occupancy),
                  age_overruns=dict(overruns))
    if interval_clock:
        report.update(max_age_lower_ns=dict(age_lower), max_age_upper_ns=dict(ages),
                      age_limit_ambiguous=dict(ambiguous))
    else:
        report["max_age_ns"] = dict(ages)
    return report


def observed_queues(root, record, settings, context, opened, closed, limits, final):
    overload_method = settings.get("overload_capture")
    require(overload_method in (None, RAW_OVERLOAD) and ("overload_peer" in record) == (overload_method == RAW_OVERLOAD),
            "Freeze and supply a negotiated Android burst capture before evaluating it")
    require(overload_method is None or ("queue_clock" in settings and settings["overload_queue"] == "android_audio_jobs"),
            "Android burst capture requires the same raw Android queue run and clock bounds")
    if "queue_clock" not in settings:
        require("queue_clock_audit" not in record, "Freeze the queue clock bounds before interval evaluation")
        evidence = record["queue_events"]
        return (queue_coverage(load_jsonl(receipt(root, evidence)), opened, closed, limits, final),
                dict(queue_events_sha256=evidence["sha256"]))

    require("queue_events" not in record, "Use original queue and clock captures for interval evaluation")
    audit = record["queue_clock_audit"]
    require(all(audit[key] == context[key] for key in (
        "run_id", "configuration_sha256", "pc_instance", "android_instance", "android_pid", "android_boot_id"
    )), "Queue audit belongs to another run, process or boot")
    if "replay_audit" in record:
        require(audit["pc_log"]["sha256"] == record["replay_audit"]["log"]["sha256"],
                "PC queue capture differs from the workload audit")
    clock, clock_sha = receipt_json(root, audit["clock"])
    require(clock["boot_id"] == audit["android_boot_id"] and clock["endpoint"] == SERIAL
            and clock["device"] == "onyx" and clock["temporary_probe_removed"] is True,
            "Clock capture belongs to another boot or device, or remains open")
    pc = pc_queues(list(receipt_records(root, audit["pc_log"])))
    require(pc["capture_ok"], "PC queue capture did not close successfully")
    _, raw_log = receipt_snapshot(root, audit["android_log"])
    device_log = raw_log.decode("utf-8-sig", errors="replace")
    android = android_queue(device_log.splitlines(), audit["android_pid"], audit["android_run_us"])
    projection = align_queues(pc, android, clock, settings["queue_clock"])
    require(projection["within_width_limit"], "Queue clock uncertainty exceeds the frozen width")
    rows = projection["pc_queue_events"] + projection["android_queue_events"]
    report = queue_coverage(rows, opened, closed, limits, final, interval_clock=True)
    report.update(clock_anchor_count=projection["anchor_count"],
                  maximum_clock_event_width_ns=projection["maximum_observed_event_width_ns"])
    trace = dict(pc_queue_log_sha256=audit["pc_log"]["sha256"], android_queue_log_sha256=audit["android_log"]["sha256"],
                 queue_clock_capture_sha256=clock_sha, android_queue_run_us=audit["android_run_us"])
    if overload_method == RAW_OVERLOAD:
        peer = record["overload_peer"]
        require(all(peer[key] == audit[key] for key in ("run_id", "configuration_sha256", "pc_instance",
                                                       "android_instance", "android_boot_id", "android_pid",
                                                       "android_run_us")), "Overload peer capture belongs to another run")
        overload = android_overload(list(receipt_records(root, peer)), android, peer["connection"])
        clock_limits = settings["queue_clock"]
        skew = clock_limits["maximum_relative_skew_ppb"]
        points, bounds, _ = anchors(clock, skew, clock_limits["maximum_anchor_gap_ns"])
        for tick in overload["android_rejected_ns"]:
            low, high = map_event(tick, points, bounds, skew)
            require(opened <= low <= high <= closed and high - low <= clock_limits["maximum_event_width_ns"],
                    "Overload rejection lies outside the frozen window or clock width")
        report["raw_overload_observation"] = overload
        trace.update(overload_peer_log_sha256=peer["sha256"], overload_android_connection=peer["connection"])
    return report, trace


def overload_observation(record, context, settings, limits, queues):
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
    if "raw_overload_observation" in queues:
        raw = queues["raw_overload_observation"]
        require(all(raw[key] == record[key] for key in ("queue", "capacity_units", "offered_units",
                                                        "rejected_units", "deferred_units", "recovered"))
                and record["pending_at_close"] == queues["final_pending"],
                "Overload summary disagrees with the negotiated burst and closed queues")
    return not (rejected + deferred > 0 and record["recovered"] and not any(record["pending_at_close"].values()))


def observed_workload(root, record, settings, context, opened, closed, minimum):
    if "replay_input" not in settings:
        require(settings["mode"] != "continuous", "Freeze the actual real-time replay input for continuous G11")
        require("replay_audit" not in record, "Replay audit needs a frozen replay input")
        rows = load_jsonl(receipt(root, record["workload"]))
        return load_coverage(rows, opened, closed, settings), {"workload_sha256": record["workload"]["sha256"]}

    require("workload" not in record, "Replay G11 requires workload derived from the original PC timing audit")
    frozen = settings["replay_input"]
    binding, binding_sha = receipt_json(root, frozen["binding"])
    timeline, timeline_sha = receipt_json(root, frozen["timeline"])
    require(timeline_sha == binding["inputs"]["timeline"]["sha256"]
            and binding["artifacts"]["pc"]["sha256"] == context["pc_sha256"]
            and binding["artifacts"]["candidate_apk"]["sha256"] == context["android_sha256"]
            and binding["artifacts"]["model_archive"]["sha256"] == context["model_archive_sha256"],
            "Frozen replay input does not bind the ordinary PC, APK, model and timeline")
    audit = record["replay_audit"]
    require(all(audit[key] == context[key] for key in ("pc_instance", "run_id", "configuration_sha256")),
            "Replay audit belongs to another PC process or run")
    records = list(receipt_records(root, audit["log"]))
    measured = verify_replay(records, binding, timeline, settings["maximum_playback_drift_ppm"])
    rows = measured["windows"]
    playback_start, playback_end = rows[0]["start_ns"], rows[-1]["end_ns"]
    preroll, drain = frozen["maximum_preroll_ns"], frozen["maximum_drain_ns"]
    require(nonnegative(preroll) and nonnegative(drain) and 0 <= playback_start - opened <= preroll
            and 0 <= closed - playback_end <= drain, "Playback is outside its frozen observation and drain window")
    require(playback_end - playback_start >= minimum * NANOSECONDS
            and measured["total_samples"] >= minimum * RATE, "Measured playback is shorter than required")
    endpoints = [row for row in records if row["type"] == "replay_resource"]
    require([row.get("phase") for row in endpoints] == ["opening", "closing"],
            "Missing PC memory observations at the playback endpoints")
    frequency = records[0]["qpc_frequency_hz"]
    brackets = []
    for row in endpoints:
        before, after = row["qpc_before"], row["qpc_after"]
        require(type(before) is int and type(after) is int and 0 < before <= after
                and nonnegative(row["pc_working_set_bytes"]) and nonnegative(row["pc_peak_working_set_bytes"])
                and 0 < row["pc_working_set_bytes"] <= row["pc_peak_working_set_bytes"],
                "Invalid PC memory observation")
        brackets.append((before * NANOSECONDS // frequency, (after * NANOSECONDS + frequency - 1) // frequency))
    require(opened <= brackets[0][0] <= brackets[0][1] <= playback_start
            and playback_end <= brackets[1][0] <= brackets[1][1] <= closed and records[-2] is endpoints[1]
            and endpoints[0]["pc_peak_working_set_bytes"] <= endpoints[1]["pc_peak_working_set_bytes"],
            "PC memory observations do not bracket the replay inside the resource window")
    workload = load_coverage(rows, playback_start, playback_end, settings)
    workload.update(playback_start_ns=playback_start, playback_end_ns=playback_end,
                    maximum_observed_playback_drift_ppm=measured["maximum_observed_playback_drift_ppm"],
                    pc_replay_peak_working_set_bytes=endpoints[1]["pc_peak_working_set_bytes"],
                    pc_replay_memory_qpc_ns=brackets)
    return workload, dict(replay_binding_sha256=binding_sha, replay_timeline_sha256=timeline_sha,
                          replay_audit_sha256=audit["log"]["sha256"])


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

    workload, workload_trace = observed_workload(root, record, settings, context, opened, closed, minimum)
    method = settings.get("resource_capture")
    require(method in (None, RAW_RESOURCES) and ("resource_audit" in record) == (method == RAW_RESOURCES),
            "Freeze and supply both raw resource captures before evaluating them")
    raw_memory = method == RAW_RESOURCES
    sample_caps = {name: limits for name, limits in caps.items() if name != "memory"} if raw_memory else caps
    peaks, final, count = resource_coverage(load_jsonl(receipt(root, record["samples"])), opened, closed,
                                            settings["maximum_sample_gap_ns"], sample_caps, context,
                                            raw_memory=raw_memory)
    resource_trace = {}
    resource_summary = {}
    if raw_memory:
        peaks["memory"], summary, resource_trace = observe_raw_resources(
            root, record["resource_audit"], settings, context, opened, closed, workload)
        resource_summary["raw_resource_observations"] = summary
    elif "pc_replay_peak_working_set_bytes" in workload:
        peaks["memory"]["pc_peak_working_set_bytes"] = max(peaks["memory"]["pc_peak_working_set_bytes"],
                                                           workload["pc_replay_peak_working_set_bytes"])
    g05 = next(rule for rule in policy["gates"] if rule["id"] == "G05")
    age_caps = g05["queue_age_caps_seconds"]
    audio, text = (age_caps[key] for key in ("pending_audio", "unsent_text"))
    require(all(type(v) in {int, float} and 0 < v < minimum for v in (audio, text)), "Invalid frozen queue ages")
    limits = dict(pc_audio_samples=audio * NANOSECONDS, android_audio_jobs=audio * NANOSECONDS,
                  pc_text_fragments=text * NANOSECONDS)
    queues, queue_trace = observed_queues(root, record, settings, context, opened, closed, limits, final)
    overload, overload_sha = receipt_json(root, record["overload"])
    overload_failed = overload_observation(overload, context, settings, limits, queues)
    for key, value in queues["peaks"].items():
        peaks["queues"][key] = max(value, peaks["queues"][key])
    violations = [f"{category}.{key}" for category, values in peaks.items()
                  for key, value in values.items() if value > caps[category][key]]
    violations.extend(key + ".age" for key, count_ in queues["age_overruns"].items() if count_)
    uncertain = [key + ".age crosses the frozen limit"
                 for key, count_ in queues.get("age_limit_ambiguous", {}).items() if count_]
    violations.extend(key + ".pending_at_close" for key, pending in final.items() if pending)
    if overload_failed:
        violations.append("overload_backpressure_or_recovery")

    trace.update(resource_context_sha256=context_sha, overload_sha256=overload_sha, candidate_run_id=run["run_id"],
                 samples_sha256=record["samples"]["sha256"], **workload_trace, **queue_trace, **resource_trace)
    statement = dict(gate="G11", scope="ordinary sustained resource and queue accounting",
                     custodian_id=settings["custodian_id"], binding=trace)
    if include_custody_statement:
        result["custody_statement"] = statement
    sealed = trusted_signers is not None and "custody_seal" in record
    if sealed:
        verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g11")
    result["trace"].update(trace)
    status = ("fail" if violations else "undetermined" if uncertain else "pass") if sealed else "undetermined"
    result.update(status=status,
                  missing=(violations or uncertain) if sealed else ["Independently sealed G11 observations and operator trust anchor"],
                  measurement=dict(custody_seal_verified=sealed, sample_count=count, workload=workload,
                                   resource_peaks=peaks, queue_accounting=queues, violations=violations,
                                   **resource_summary))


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
