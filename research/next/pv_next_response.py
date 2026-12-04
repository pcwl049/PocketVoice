"""G05 response gate for frozen, paired microphone and publication observations."""
import argparse
from collections import defaultdict
from fractions import Fraction
import hashlib
import math
from pathlib import Path
from random import Random

from pv_next_blind_review import indexed
from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import clusters, confirmation_inputs, decide, final_publications, read_json, receipt
from pv_next_eval import clean, load_jsonl, require, utc_time, valid_hash


ARMS = ("baseline", "candidate")
METHOD = "paired-cluster-bootstrap-nearest-rank-v1"
SOURCE_CHANNELS = {
    "hardware_clock": ("input_kind", "pc_clock_id", "recorded_pcm_sha256", "sample_rate", "continuous", "anchors", "source_segments"),
    "manual_boundaries": ("recorded_pcm_sha256", "annotation", "first_speech_frames", "last_speech_frames"),
    "stable_commits": ("connection_epoch", "publication_id", "final_commit_ns", "final_state",
                       "stable_text_sha256", "commit_segment", "expected_packets"),
    "sender_capture": ("connection_epoch", "audio_tasks", "eligible_fragments", "fragments"),
    "receiver_capture": ("surface", "observer_id", "receiver_clock_id", "publication_id",
                         "rendered_text_sha256", "fragments"),
}
MEASUREMENTS = {
    "short_final": ("last valid speech", "PC final stable text"),
    "stream_first": ("first valid speech", "PC first stable text span"),
    "word_commit": ("word end", "corresponding text steadily committed"),
    "local_send": ("stable content eligible to send", "actual local send"),
}


def timestamp(value):
    require(type(value) is int and value >= 0, "Expected nonnegative integer nanoseconds")
    return value


def bind_rows(root, run, name, cases):
    table = indexed(load_jsonl(receipt(root, run[name])), "utterance_id")
    require(table.keys() == cases.keys(), f"{name} must cover every preregistered timing input")
    for item in table.values():
        require(item["run_id"] == run["run_id"] and item["configuration_sha256"] == run["configuration_sha256"],
                f"{name} run or configuration differs")
    return table


def interval(value):
    require(isinstance(value, list) and len(value) == 2 and timestamp(value[0]) <= timestamp(value[1]),
            "Invalid ordered timestamp or frame interval")
    return tuple(value)


def capture_clock(capture, max_drift_ppm, max_uncertainty_ns, *, input_kind="physical_microphone"):
    require(capture["input_kind"] == input_kind and capture["annotation"] == "human_verified_speech"
            and capture["continuous"] is True and valid_hash(capture["recorded_pcm_sha256"]),
            "A continuous capture of the required source and verified speech boundaries are required")
    rate = capture["sample_rate"]
    require(type(rate) is int and rate > 0, "Invalid captured sample rate")
    require(isinstance(capture["anchors"], list) and len(capture["anchors"]) >= 2, "Missing hardware clock anchors")
    anchors = []
    for row in capture["anchors"]:
        require(row["timestamp_valid"] is True, "Capture device timestamp invalid")
        frame = timestamp(row["frame"])
        low, high = interval(row["pc_qpc_ns"])
        require(high - low <= max_uncertainty_ns, "Capture clock anchor uncertainty exceeds the frozen limit")
        require(not anchors or (anchors[-1][0] < frame and anchors[-1][2] <= low),
                "Capture hardware clock is discontinuous or reversed")
        if anchors:
            prev_frame, prev_low, prev_high = anchors[-1]
            expected = Fraction((frame - prev_frame) * 1_000_000_000, rate)
            drift = expected * max_drift_ppm / 1_000_000
            require(low - prev_high <= expected + drift and high - prev_low >= expected - drift,
                    "Hardware frame clock does not fit the calibrated sample rate")
        anchors.append((frame, low, high))
    return anchors


def time_at(anchors, frame):
    for (first, a, b), (last, c, d) in zip(anchors, anchors[1:]):
        if first <= frame <= last:
            weight = Fraction(frame - first, last - first)
            return a + weight * (c - a), b + weight * (d - b)
    raise ValueError("Speech boundary outside bracketing capture clock")


def speech_time(anchors, boundary):
    early, late = interval(boundary)
    return time_at(anchors, early)[0], time_at(anchors, late)[1]


def after(start, finish):
    # The earlier possible boundary yields the larger latency. An overlap below
    # zero is permissible only where the capture uncertainty can explain it.
    low, high = finish - start[1], finish - start[0]
    require(high >= 0, "Stable response occurred before the earliest plausible speech boundary")
    return float(max(0, low) / 1_000_000), float(high / 1_000_000)


def validate_display(view, entry, fragments, publication):
    valid_text = hashlib.sha256(publication["published_text"].encode("utf-8")).hexdigest()
    require(view["surface"] == "VRChat" and clean(view["observer_id"])
            and view["publication_id"] == entry["publication_id"] and view["rendered_text_sha256"] == valid_text,
            "VRChat display observation does not bind the published text")
    visible = indexed(view["fragments"], "fragment_id")
    require(list(visible) == list(fragments) and clean(view["receiver_clock_id"]),
            "VRChat receipt is missing a fragment or has a different presentation order")
    stamps = []
    for identifier, shown in visible.items():
        tick = timestamp(shown["observed_ns"])
        sent = fragments[identifier]
        require(shown["packet_sha256"] == sent["packet_sha256"]
                and (not stamps or tick >= stamps[-1]),
                "VRChat observation differs from the sent packet order")
        require(shown.get("rendered_fragment_sha256") == sent["text_sha256"],
                "VRChat fragment observation does not match the text in the actual UDP packet")
        stamps.append(tick)
    # Remote timestamps remain in the receiving clock. No cross-clock latency
    # is inferred from a valid display order.
    return (stamps[-1] - stamps[0]) / 1_000_000


def verify_packet(packet):
    data = bytes.fromhex(packet["udp_payload_hex"])
    require(hashlib.sha256(data).hexdigest() == packet["packet_sha256"],
            "Captured UDP bytes differ from the declared packet")
    prefix = b"/chatbox/input\x00\x00,sTF\x00\x00\x00\x00"
    require(data.startswith(prefix) and len(data) % 4 == 0,
            "Captured datagram is not a published ChatBox input packet")
    raw, null, trailer = data[len(prefix):].partition(b"\x00")
    require(null and bool(raw.decode("utf-8").strip()) and len(trailer) <= 3 and not any(trailer),
            "Captured ChatBox payload is empty or malformed")
    return hashlib.sha256(raw).hexdigest()


def source_ledgers(root, run, cases, trace):
    receipts = run["timing_sources"]
    require(receipts.keys() == SOURCE_CHANNELS.keys(), "Missing independent G05 recorder ledgers")
    tables = {}
    for channel, reference in receipts.items():
        rows = indexed(load_jsonl(receipt(root, reference)), "utterance_id")
        require(rows.keys() == cases.keys(), "Original timing recorder does not cover every frozen case")
        for row in rows.values():
            require(row["channel"] == channel and row["run_id"] == run["run_id"]
                    and row["configuration_sha256"] == run["configuration_sha256"],
                    "Original timing channel belongs to a different run or configuration")
        tables[channel] = rows
    trace["timing_sources_sha256"] = {name: reference["sha256"] for name, reference in receipts.items()}
    return tables


def reconcile_recorders(raw, uid, source, host, view, operator_id, streaming):
    expected = dict(hardware_clock=source, manual_boundaries=source, stable_commits=host,
                    sender_capture=host, receiver_capture=view)
    for channel, projection in expected.items():
        observed = raw[channel][uid]
        fields = SOURCE_CHANNELS[channel]
        if streaming and channel == "manual_boundaries":
            fields += ("word_end_frames",)
        if streaming and channel == "stable_commits":
            fields += ("stable_prefixes", "first_stable_ns", "word_commit_ns")
        require(all(observed[key] == projection[key] for key in ("audio_sha256", *fields)),
                f"Timing summary differs from original {channel} observations")
    annotator = raw["manual_boundaries"][uid]["annotator_id"]
    require(clean(annotator) and annotator != operator_id, "Speech annotation must be independently recorded")


def load_arm(evidence, root, arm, cases, rows, publications, trace, caps, streaming_enabled, load, clock_limits):
    run = evidence[arm]
    normal = run["timing_conditions"]
    require(normal["load_id"] == load["id"] and normal["device_id"] == load["primary_device_id"]
            and normal["model_ready"] is True and type(normal["clients"]) is int and normal["clients"] == 1
            and normal["prior_backlog"] is False and normal["normal_channel_capacity"] is True
            and clean(normal["operator_id"])
            and normal["streaming_enabled"] is streaming_enabled
            and normal["pc_phone_transport"] in {"USB", "stable_local_network"},
            "Run does not meet the frozen normal-load conditions")
    names = ("microphone_timing", "pc_publication_timing", "vrchat_display_timing")
    capture, host, display = [bind_rows(root, run, name, cases) for name in names]
    trace[arm].update({f"{name}_sha256": run[name]["sha256"] for name in names})
    trace[arm]["timing_conditions_sha256"] = hashlib.sha256(statement_bytes(normal)).hexdigest()
    originals = source_ledgers(root, run, cases, trace[arm])
    delays = {kind: {} for kind in MEASUREMENTS}
    audio_failures = text_failures = unpublished = unpublished_with_local_commit = 0
    violations = fragment_total = visible_count = 0
    last_send, display_spans = {}, []
    requests, publications_seen, packets_seen = set(), set(), set()
    for uid, case in cases.items():
        source, entry, view, publication = capture[uid], host[uid], display[uid], publications[uid]
        require(source["audio_sha256"] == entry["audio_sha256"] == view["audio_sha256"] == rows[uid]["audio_sha256"]
                and entry["recorded_pcm_sha256"] == source["recorded_pcm_sha256"]
                and clean(source["pc_clock_id"]) and source["pc_clock_id"] == entry["pc_clock_id"]
                and view["observer_id"] != normal["operator_id"], "Timing arms contain the wrong input, clock or observer")
        reconcile_recorders(originals, uid, source, entry, view, normal["operator_id"], case["scenario"] == "stream")
        anchors = capture_clock(source, *clock_limits)
        speech_first = speech_time(anchors, source["first_speech_frames"])
        speech_last = speech_time(anchors, source["last_speech_frames"])
        frame_min = source["last_speech_frames"][0] - source["first_speech_frames"][1]
        frame_max = source["last_speech_frames"][1] - source["first_speech_frames"][0]
        require(frame_min > 0, "Speech end does not follow the first speech interval")
        if case["scenario"] == "short":
            require(source["sample_rate"] <= frame_min <= frame_max <= 6 * source["sample_rate"],
                    "Short utterance is outside the predeclared 1–6 second range")
        else:
            require(60 * source["sample_rate"] <= frame_min <= frame_max <= 300 * source["sample_rate"],
                    "Continuous speech is outside the predeclared 1–5 minute range")

        generation = entry["connection_epoch"]
        require(clean(generation), "Missing connection epoch")
        tasks = entry["audio_tasks"]
        require(isinstance(tasks, list) and tasks, "Missing audio task ledger")
        require(source["source_segments"] == [task["segment"] for task in tasks],
                "Audio terminal ledger differs from capture admission records")
        for task in tasks:
            segment = task["segment"]
            key = entry["pc_clock_id"], generation, segment
            require(type(segment) is int and segment > 0 and key not in requests,
                    "Audio task ID repeated or out of scope")
            requests.add(key)
            queued, terminal = timestamp(task["queued_ns"]), timestamp(task["terminal_ns"])
            require(queued <= terminal and task["outcome"] in {"text", "no_text", "expired", "failed", "cancelled"},
                    "Audio task lacks an ordered terminal")
            if task["outcome"] == "text" or task["outcome"] == "no_text":
                sent = timestamp(task["sent_ns"])
                require(queued <= sent <= terminal, "Audio task send order is invalid")
                violations += sent - queued > caps["audio_ns"]
            else:
                audio_failures += 1
                violations += terminal - queued > caps["audio_ns"]
        published = publication["outcome"] == "published"
        final = entry["final_commit_ns"]
        if not published:
            require(not view["fragments"], "No-publication record contradicts the VRChat ledger")
            unpublished += 1
            unpublished_with_local_commit += final is not None
        if published or final is not None:
            require(clean(entry["publication_id"]) and entry["publication_id"] not in publications_seen,
                    "Missing or repeated commit publication ID")
            publications_seen.add(entry["publication_id"])
            final = timestamp(final)
            commit_task = next((task for task in tasks if task["segment"] == entry["commit_segment"]), {})
            require(entry["final_state"] == "stable_nonempty_commit" and final >= speech_last[0]
                    and commit_task.get("outcome") == "text" and commit_task["terminal_ns"] <= final
                    and valid_hash(entry["stable_text_sha256"])
                    and commit_task["reply_text_sha256"] == entry["stable_text_sha256"],
                    "Final PC commit does not follow successful recognition")
        fragments = indexed(entry["fragments"], "fragment_id")
        eligible_fragments = indexed(entry["eligible_fragments"], "fragment_id")
        require((not published or fragments) and list(eligible_fragments) == list(fragments),
                "Local sends differ from admitted text fragments")
        require(entry["expected_packets"] == [admission["packet_sha256"] for admission in eligible_fragments.values()],
                "Admitted fragments differ from the stable publication packet plan")
        last_send[uid] = 0.0
        times, successful = [], {}
        for identifier, fragment in fragments.items():
            require(identifier not in packets_seen and valid_hash(fragment["packet_sha256"]),
                    "Missing or repeated physical send identity")
            packets_seen.add(identifier)
            admission = eligible_fragments[identifier]
            require(admission["packet_sha256"] == fragment["packet_sha256"],
                    "Physical send differs from the admitted packet")
            queued, eligible = timestamp(admission["queued_ns"]), timestamp(admission["eligible_ns"])
            require(queued <= eligible, "Local send eligibility precedes queue admission")
            # Streaming spans can be eligible before the final commit, unlike an ordinary final.
            if not streaming_enabled:
                require(final is not None and final <= queued, "Local send queue preceded final commit")
            if fragment["outcome"] != "sent_nonempty":
                require(fragment["outcome"] in {"expired", "failed", "cancelled"}
                        and queued <= timestamp(fragment["terminal_ns"]), "Text fragment lacks an ordered terminal")
                text_failures += 1
                violations += fragment["terminal_ns"] - queued > caps["text_ns"]
                continue
            text_sha256 = verify_packet(fragment)
            sent = timestamp(fragment["sent_ns"])
            require(queued <= eligible <= sent and (not times or times[-1] <= sent), "Local send order is invalid")
            times.append(sent)
            successful[identifier] = dict(packet_sha256=fragment["packet_sha256"], text_sha256=text_sha256)
            lag = (sent - eligible) / 1_000_000
            last_send[uid] = max(last_send[uid], lag)
            violations += sent - queued > caps["text_ns"]
        fragment_total += len(successful)
        if not published:
            continue
        require(successful, "Published observation lacks a successful send")
        delays["local_send"][uid] = [(last_send[uid], last_send[uid])]
        display_spans.append(validate_display(view, entry, successful, publication))
        visible_count += len(successful)
        if case["scenario"] == "short":
            delays["short_final"][uid] = [after(speech_last, final)]
        if case["scenario"] == "stream":
            first = timestamp(entry["first_stable_ns"])
            require(first <= final, "First stable span follows final commit")
            prior_text, prior_stamp = "", -1
            prefix_times = []
            for prefix in entry["stable_prefixes"]:
                text, stamp = prefix["text"], timestamp(prefix["committed_ns"])
                require(isinstance(text, str) and text.startswith(prior_text) and len(text) > len(prior_text)
                        and prior_stamp <= stamp <= final, "A committed stable prefix was rewritten or reordered")
                prior_text, prior_stamp = text, stamp
                prefix_times.append(stamp)
            require(prefix_times and prefix_times[0] == first and
                    hashlib.sha256(prior_text.encode("utf-8")).hexdigest() == entry["stable_text_sha256"],
                    "Stable prefix stream does not match its first event and final text")
            delays["stream_first"][uid] = [after(speech_first, first)]
            require(set(case["word_ids"]) == set(source["word_end_frames"]) == set(entry["word_commit_ns"]),
                    "Timing does not cover the preregistered verified word boundaries")
            words = []
            prior_word_end, prior_commit = source["first_speech_frames"][0], first
            for word in case["word_ids"]:
                commit = timestamp(entry["word_commit_ns"][word])
                word_end = interval(source["word_end_frames"][word])
                require(commit in prefix_times and prior_commit <= commit and prior_word_end <= word_end[0]
                        and word_end[1] <= source["last_speech_frames"][1],
                        "Word boundaries or commits do not follow the stable stream")
                words.append(after(speech_time(anchors, word_end), commit))
                prior_word_end, prior_commit = word_end[0], commit
            delays["word_commit"][uid] = words
    return delays, dict(expected=len(cases), audio_terminal_failures=audio_failures, text_terminal_failures=text_failures,
                        unpublished_requests=unpublished, unpublished_with_local_commit=unpublished_with_local_commit,
                        queue_age_violations=violations,
                        sent_fragments=fragment_total, vrchat_observed_fragments=visible_count,
                        max_receiver_display_span_ms=max(display_spans, default=None),
                        max_fragment_eligibility_to_send_ms=max(last_send.values(), default=None))


def rank(values, percentile):
    return sorted(values)[math.ceil(percentile * len(values)) - 1]


def paired_quantiles(grouped, *, fraction, confidence, resamples, seed):
    """Resample both arms with the same whole source clusters and bracket clock error."""
    groups = list(grouped.values())
    require(len(groups) >= 2 and all(left and right for left, right in groups), "Insufficient paired timing clusters")

    def quantiles(group_indices):
        left, right = [], []
        for index in group_indices:
            a, b = groups[index]
            left.extend(a)
            right.extend(b)
        lower = [rank([lo for lo, _ in rows], fraction) for rows in (left, right)]
        upper = [rank([hi for _, hi in rows], fraction) for rows in (left, right)]
        return lower, upper

    point = quantiles(range(len(groups)))
    random = Random(seed)
    lower_candidate, upper_candidate, relative_low, relative_high = [], [], [], []
    relative_defined = True
    for _ in range(resamples):
        lo, hi = quantiles([random.randrange(len(groups)) for _ in groups])
        lower_candidate.append(lo[1])
        upper_candidate.append(hi[1])
        if lo[0] <= 0:
            relative_defined = False
        else:
            relative_low.append(lo[1] / hi[0] - 1)
            relative_high.append(hi[1] / lo[0] - 1)
    tail = (1 - confidence) / 2
    return dict(clusters=len(groups), baseline_quantile_ms=[point[0][0], point[1][0]],
                candidate_quantile_ms=[point[0][1], point[1][1]],
                candidate_interval_ms=[rank(lower_candidate, tail), rank(upper_candidate, 1 - tail)],
                relative_degradation_interval=(
                    [rank(relative_low, tail), rank(relative_high, 1 - tail)] if relative_defined else None))


def upper_status(bounds, threshold):
    if bounds is None:
        return "undetermined"
    return "pass" if bounds[1] <= threshold else "fail" if bounds[0] > threshold else "undetermined"


def decide_response(gate, policy, policy_sha, evidence, root, result, *,
                    trusted_signers=None, include_custody_statement=False):
    trace = {"gates_sha256": policy_sha}
    prereg, frozen, _, rows = confirmation_inputs(policy_sha, evidence, root, {"trace": trace})
    settings = prereg["g05"]
    require(settings["method"] == METHOD, "G05 response method differs from frozen policy")
    streaming = settings["streaming_enabled"]
    require(type(streaming) is bool and gate["relative_to"] == policy["comparison"]["baseline"],
            "G05 stream mode or comparison baseline is not frozen")
    load = gate["normal_load"]["formal_load_definition"]
    require(isinstance(load, dict) and clean(load.get("id")) and clean(load.get("primary_device_id")),
            "Frozen normal load and primary device required")
    cases, case_sha = read_json(receipt(root, settings["cases"]))
    require(cases and cases.keys() <= rows.keys() and any(case["scenario"] == "short" for case in cases.values()),
            "Frozen G05 cases must select D-core windows and include everyday short speech")
    for case in cases.values():
        require(case["scenario"] == "short" or (streaming and case["scenario"] == "stream"
                and isinstance(case["word_ids"], list) and case["word_ids"] and
                all(clean(word) for word in case["word_ids"]) and len(set(case["word_ids"])) == len(case["word_ids"])),
                "Streaming cases require a frozen list of verified words")
    require(not streaming or any(case["scenario"] == "stream" for case in cases.values()),
            "Streaming mode requires first-span and word-end cases")
    rights, rights_sha = read_json(receipt(root, settings["rights"]))
    require(rights["scope"] == "G05 paired microphone and display" and clean(rights["custodian_id"])
            and utc_time(rights["authorized_at"]) <= frozen and rights["audio_sha256"] ==
            sorted(rows[uid]["audio_sha256"] for uid in cases), "G05 capture rights do not bind the frozen cases")
    trace.update(cases_sha256=case_sha, rights_sha256=rights_sha)
    publications, _ = final_publications(policy, evidence, root, prereg, frozen, rows, trace)
    audio = gate["queue_age_caps_seconds"]["pending_audio"]
    text = gate["queue_age_caps_seconds"]["unsent_text"]
    require(all(type(value) in {int, float} and math.isfinite(value) and value > 0 for value in (audio, text)),
            "Frozen queue limits are required")
    caps = {"audio_ns": audio * 1_000_000_000, "text_ns": text * 1_000_000_000}
    ppm, uncertainty = settings["max_clock_drift_ppm"], settings["max_anchor_width_ns"]
    require(type(ppm) is int and 0 <= ppm < 1_000_000 and type(uncertainty) is int and uncertainty >= 0,
            "Invalid preregistered capture-clock tolerances")
    delays, observations = {}, {}
    for arm in ARMS:
        delays[arm], observations[arm] = load_arm(evidence, root, arm, cases, rows,
                                                  publications[arm], trace, caps, streaming, load, (ppm, uncertainty))

    confidence = policy["comparison"]["confidence_level"]
    minimum, repetitions, seed = (settings[key] for key in ("min_clusters", "resamples", "seed"))
    relative_limit = gate["max_relative_P95_degradation_fraction"]
    dedicated = settings.get("dedicated_metric")
    improvement = settings.get("required_P95_improvement_fraction")
    require(type(confidence) in {int, float} and 0 < confidence < 1 and type(minimum) is int and minimum >= 2
            and type(repetitions) is int and 200 <= repetitions <= 20000 and type(seed) is int
            and type(relative_limit) in {int, float} and 0 <= relative_limit < 1, "Invalid frozen timing statistics")
    require(dedicated is None or (dedicated in MEASUREMENTS and
            (streaming or dedicated not in {"stream_first", "word_commit"})
            and type(improvement) in {int, float} and 0 < improvement < 1),
            "Dedicated latency work requires a frozen applicable improvement threshold")
    targets = {(rule["start"], rule["end"]): rule for rule in gate["absolute_budgets"]}
    require(len(targets) == len(gate["absolute_budgets"]) and set(targets) == set(MEASUREMENTS.values()),
            "Unsupported or ambiguous G05 timing endpoints")
    failed_delivery = {arm for arm, counters in observations.items()
                       if any(counters[key] for key in ("audio_terminal_failures", "text_terminal_failures",
                                                       "unpublished_requests", "queue_age_violations"))}
    measurements, statuses, missing = {}, [], []
    cluster = clusters(rows)
    if failed_delivery:
        statuses.append("fail" if "candidate" in failed_delivery else "undetermined")
        missing.append("normal-load delivery or queue-age constraint violated")
    else:
        for metric, label in MEASUREMENTS.items():
            if metric in {"stream_first", "word_commit"} and not streaming:
                continue
            baseline, candidate = (delays[arm][metric] for arm in ARMS)
            require(baseline.keys() == candidate.keys(), "Timing observations are missing a paired arm")
            grouped = defaultdict(lambda: ([], []))
            for uid in sorted(baseline):
                grouped[cluster[uid]][0].extend(baseline[uid])
                grouped[cluster[uid]][1].extend(candidate[uid])
            if len(grouped) < minimum:
                statuses.append("undetermined")
                missing.append(f"{metric}: insufficient independent paired clusters")
                continue
            measurements[metric] = {}
            for percentile, fraction in (("P50", 0.5), ("P95", 0.95)):
                budget = targets[label].get(f"{percentile}_seconds")
                if budget is None and percentile == "P50":
                    continue
                require(type(budget) in {int, float} and math.isfinite(budget) and budget > 0, "Frozen absolute budget missing")
                values = paired_quantiles(grouped, fraction=fraction, confidence=confidence,
                                           resamples=repetitions, seed=seed)
                statuses.append(upper_status(values["candidate_interval_ms"], 1000 * budget))
                values["absolute_budget_ms"] = 1000 * budget
                if percentile == "P95":
                    statuses.append(upper_status(values["relative_degradation_interval"], relative_limit))
                    values["relative_degradation_limit"] = relative_limit
                    if metric == dedicated:
                        statuses.append(upper_status(values["relative_degradation_interval"], -improvement))
                        values["required_improvement_fraction"] = improvement
                measurements[metric][percentile] = values

    status = "fail" if "fail" in statuses else "pass" if set(statuses) == {"pass"} else "undetermined"
    if "undetermined" in statuses and not missing:
        missing.append("intervals do not resolve G05 thresholds")
    result["trace"].update(trace)
    statement = dict(gate="G05", scope="paired microphone, PC publication and VRChat display",
                     custodian_id=rights["custodian_id"], binding=trace)
    if include_custody_statement:
        result["custody_statement"] = statement
    evidence_record = evidence["response"]
    sealed = trusted_signers is not None and "custody_seal" in evidence_record
    if sealed:
        verify_custody(root, evidence_record, statement, trusted_signers, namespace="pocketvoice-g05")
    else:
        status = "undetermined"
        missing.append("independently sealed G05 custody evidence and operator trust anchor")
    result.update(status=status, missing=missing,
                  measurement=dict(method=METHOD, custody_seal_verified=sealed, confidence=confidence,
                                   streaming_enabled=streaming, per_arm=observations, metrics=measurements))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    gate, = [row for row in report["gates"] if row["id"] == "G05"]
    if "custody_statement" not in gate:
        parser.exit(1, f"G05 evidence incomplete: {', '.join(gate['missing'])}\n")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(gate["custody_statement"]))


if __name__ == "__main__":
    main()
