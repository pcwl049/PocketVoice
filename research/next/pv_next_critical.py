"""Reconcile G04 critical opportunities and paired non-target send exposure."""
import argparse
from collections import defaultdict
from fractions import Fraction
import math
from pathlib import Path

from pv_next_blind_review import indexed
from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import (clusters, confirmation_inputs, decide, final_publications,
                               receipt_json, receipt_records, validate_source_windows)
from pv_next_eval import clean, require, utc_time, valid_hash, validate_manifest
from pv_next_stats import bounded_cluster_ratio_interval, poisson_rate_lower_bound, poisson_rate_upper_bound


ARMS = ("baseline", "candidate")
COVERAGE = {"evaluated_input", "link", "sender_monitor", "receiver_monitor"}
METHOD = "paired-cluster-bounds-and-matched-poisson-v1"


def condition(low, high, limit):
    return "pass" if high <= limit else "fail" if low > limit else "undetermined"


def bound(rows, tail):
    if not rows:
        return 0.0, 1.0
    return bounded_cluster_ratio_interval(((yes, 0, total) for yes, total in rows), tail_probability=tail)


def paired_opportunity_verdicts(settings, root, rows, publications, evidence, trace, categories,
                                *, ratings_key="critical_ratings"):
    opportunities = indexed(receipt_records(root, settings["opportunities"]), "opportunity_id")
    trace["opportunities_sha256"] = settings["opportunities"]["sha256"]
    distinct = set()
    for item in opportunities.values():
        uid, category = item["utterance_id"], item["category"]
        require(uid in rows and category in categories, "Opportunity outside frozen critical categories or D-core")
        source = rows[uid]
        start, end = interval(item["span"], source["end_sample"] - source["start_sample"])
        require(item["audio_sha256"] == source["audio_sha256"], "Critical opportunity audio does not match D-core")
        anchor = uid, category, start, end
        require(anchor not in distinct, "Duplicate critical opportunity source anchor")
        distinct.add(anchor)
    checks = {}
    for arm in ARMS:
        run = evidence[arm]
        require(run["critical_rating_source"] == "blinded_semantic_adjudication", "Critical verdicts must be blinded semantic judgments")
        grades = indexed(receipt_records(root, run[ratings_key]), "opportunity_id")
        require(set(grades) == set(opportunities), "Critical verdicts must cover all frozen opportunities")
        for key, grade in grades.items():
            require(type(grade["correct"]) is bool
                    and grade["publication_sha256"] == trace[arm]["final_publication_sha256"]
                    and grade["opportunities_sha256"] == trace["opportunities_sha256"],
                    "Critical verdict missing or bound to a different publication")
        trace[arm][f"{ratings_key}_sha256"] = run[ratings_key]["sha256"]
        checks[arm] = grades

    for key, item in opportunities.items():
        uid = item["utterance_id"]
        baseline, candidate = (checks[arm][key]["correct"] and
                               publications[arm][uid]["outcome"] == "published" for arm in ARMS)
        yield item, baseline, candidate


def critical_opportunities(gate, settings, root, rows, publications, evidence, trace, confidence):
    categories = gate["critical_subsets"]["separate_scoring_opportunities"]
    required = {"numbers/units", "negation", "entities", "leading/trailing omissions"}
    require(set(categories) == required and len(categories) == len(required), "Invalid critical-subset policy")
    cluster_ids = clusters(rows)
    grouped = {category: defaultdict(lambda: [0, 0, 0, 0, 0, 0]) for category in categories}
    harm_by_cluster = defaultdict(lambda: [0, 0])
    for item, baseline, candidate in paired_opportunity_verdicts(
            settings, root, rows, publications, evidence, trace, required):
        uid = item["utterance_id"]
        totals = grouped[item["category"]][cluster_ids[uid]]
        totals[0] += 1
        totals[1] += not baseline
        totals[2] += not candidate
        totals[3] += baseline and not candidate
        totals[4] += not baseline and candidate
        totals[5] += baseline
        if baseline:
            harm = harm_by_cluster[cluster_ids[uid]]
            harm[0] += not candidate
            harm[1] += 1

    result, statuses = {}, []
    difference_limit = gate["critical_subsets"]["max_delta_percentage_points"]
    harm_limit = gate["harmful_changes"]["max_fraction"]
    require(type(difference_limit) in {float, int} and math.isfinite(difference_limit) and difference_limit >= 0
            and type(harm_limit) in {float, int} and 0 < harm_limit <= 1, "Invalid critical-content limits")
    for category, cells in grouped.items():
        require(cells, f"No frozen opportunities for {category}")
        groups = list(cells.values())
        n, base_errors, cand_errors, broken, fixed, correct_in_b0 = map(sum, zip(*groups))
        tail = (1 - confidence) / 4
        broken_ci = bound([(r[3], r[0]) for r in groups], tail)
        fixed_ci = bound([(r[4], r[0]) for r in groups], tail)
        delta = [100 * (broken_ci[0] - fixed_ci[1]), 100 * (broken_ci[1] - fixed_ci[0])]
        harmful = bound([(r[3], r[5]) for r in groups if r[5]], (1 - confidence) / 2)
        statuses.append(condition(*delta, difference_limit))
        result[category] = dict(clusters=len(groups), opportunities=n, baseline_errors=base_errors,
                                candidate_errors=cand_errors, broken=broken, fixed=fixed,
                                baseline_correct=correct_in_b0, delta_pp=100 * (broken - fixed) / n,
                                delta_interval_pp=delta, harmful_fraction_interval=harmful)
    counts = list(harm_by_cluster.values())
    lower, upper = bound(counts, (1 - confidence) / 2)
    pooled = dict(baseline_correct=sum(r[1] for r in counts), broken=sum(r[0] for r in counts),
                  clusters=len(counts), interval=[lower, upper], limit=harm_limit)
    statuses.append(condition(lower, upper, harm_limit) if counts else "undetermined")
    return result, pooled, statuses


def interval(value, length):
    require(isinstance(value, list) and len(value) == 2
            and all(type(n) is int for n in value) and 0 <= value[0] < value[1] <= length,
            "Invalid source-relative sample interval")
    return tuple(value)


def spans(values, length):
    require(isinstance(values, list), "Missing measured coverage intervals")
    result = []
    for start, end in sorted(interval(value, length) for value in values):
        require(not result or start >= result[-1][1], "Overlapping intervals in one coverage recorder")
        if result and start == result[-1][1]:
            result[-1] = (result[-1][0], end)
        else:
            result.append((start, end))
    return result


def intersect(left, right):
    result = []
    i = j = 0
    while i < len(left) and j < len(right):
        a, b = left[i]
        c, d = right[j]
        if max(a, c) < min(b, d):
            result.append((max(a, c), min(b, d)))
        i += b <= d
        j += d <= b
    return result


def check_run_identity(record, run):
    require(record["run_id"] == run["run_id"] and record["configuration_sha256"] == run["configuration_sha256"],
            "Observation belongs to a different run or configuration")


def positive_control(root, run):
    control, _ = receipt_json(root, run["positive_control"])
    check_run_identity(control, run)
    publication_id = control["publication_id"]
    sent, _ = receipt_json(root, control["send_evidence"])
    display, _ = receipt_json(root, control["display_evidence"])
    check_run_identity(sent, run)
    check_run_identity(display, run)
    require(clean(publication_id) and publication_id == sent["publication_id"] == display["publication_id"]
            and sent["success"] is True and sent["nonempty_text"] is True
            and display["surface"] == "VRChat" and display["nonempty_display_observed"] is True
            and valid_hash(sent["text_sha256"]) and sent["text_sha256"] == display["rendered_text_sha256"],
            "Missing matched positive send and external display evidence")
    sent_at, seen_at = utc_time(sent["sent_at"]), utc_time(display["observed_at"])
    require(utc_time(run["started_at"]) <= sent_at <= seen_at <= utc_time(run["completed_at"]),
            "Positive display control falls outside the measured run or occurs before sending")
    return publication_id, sent_at, seen_at


def raw_coverage(root, run, sources, captures):
    records = {}
    require(set(captures) == COVERAGE, "Require original observations for all four coverage channels")
    for kind, capture in captures.items():
        rows = indexed(receipt_records(root, capture), "utterance_id")
        require(rows.keys() == sources.keys(), "Original monitor coverage differs from frozen negative windows")
        for uid, row in rows.items():
            check_run_identity(row, run)
            require(row["channel"] == kind and row["audio_sha256"] == sources[uid]["audio_sha256"],
                    "Original monitor record does not bind its input and channel")
        records[kind] = rows
    return records


def observations(root, run, rows, public_trace):
    require(run["non_target_mode"] == "measured_live_production", "A development or offline negative run cannot qualify")
    publication_id, sent_at, seen_at = positive_control(root, run)
    captures = run["negative_capture_sources"]
    originals = raw_coverage(root, run, rows, captures)
    windows = indexed(receipt_records(root, run["negative_observations"]), "utterance_id")
    require(set(windows) == set(rows), "Qualified negative windows must all have recorded coverage")
    public_trace.update(negative_observations_sha256=run["negative_observations"]["sha256"],
                        positive_control_sha256=run["positive_control"]["sha256"],
                        negative_capture_sources_sha256={key: value["sha256"] for key, value in captures.items()})
    start, end = utc_time(run["started_at"]), utc_time(run["completed_at"])
    observed_windows = {}
    clock = []
    event_ids = set()
    for uid, window in windows.items():
        source = rows[uid]
        length = source["end_sample"] - source["start_sample"]
        require(window["audio_sha256"] == source["audio_sha256"]
                and set(window["coverage"]) == COVERAGE, "An observation differs from the frozen negative input")
        began, ended = utc_time(window["opened_at"]), utc_time(window["drained_at"])
        require(start <= began < ended <= end, "Negative observation outside the measured run")
        require(ended <= sent_at or seen_at <= began, "Positive control overlaps eligible non-target observation")
        clock.append((began, ended))
        covered = [(0, length)]
        for key in sorted(COVERAGE):
            raw = originals[key][uid]
            require(utc_time(raw["opened_at"]) == began and utc_time(raw["drained_at"]) == ended,
                    "Original monitor timing differs from observation")
            observed = spans(raw["intervals"], length)
            require(observed == spans(window["coverage"][key], length), "Reported coverage differs from original monitor")
            covered = intersect(covered, observed)
        played = sum(b - a for a, b in spans(window["coverage"]["evaluated_input"], length))
        require(Fraction(played, source["sample_rate"]) <= (ended - began).total_seconds(),
                "Negative observation clock cannot account for evaluated audio")
        events = {}
        require(isinstance(window["send_events"], list), "Missing negative send event ledger")
        require(window["send_events"] == originals["sender_monitor"][uid]["send_events"],
                "Reported send events differ from original sender ledger")
        for event in window["send_events"]:
            identity = event["event_id"]
            require(clean(identity) and clean(event["publication_id"]) and identity not in event_ids
                    and event["publication_id"] != publication_id
                    and event["kind"] in {"text", "typing", "clear"}
                    and type(event["success"]) is bool and type(event["nonempty_text"]) is bool
                    and (event["kind"] == "text") == event["nonempty_text"], "Invalid or reused send event")
            interval(event["source_span"], length)
            require(began <= utc_time(event["sent_at"]) <= ended, "Send event outside observation and drain")
            require(identity not in events or events[identity] == event, "Conflicting records for one send event")
            events[identity] = event
        event_ids.update(events)
        observed_windows[uid] = covered, [event for event in events.values()
                                           if event["success"] and event["nonempty_text"]]
    ordered = sorted(clock)
    require(all(left[1] <= right[0] for left, right in zip(ordered, ordered[1:])),
            "Negative windows overlap in the same real-time run")
    return observed_windows


def negative_sources(settings, root, trace):
    rows, _ = validate_manifest(list(receipt_records(root, settings["negative_manifest"])))
    require(all(row["research_role"] == "D-negative" and row["split"] == "confirmation"
                and row["qc_status"] == "checked" for row in rows.values()),
            "Only reviewed confirmation D-negative windows may qualify")
    trace["negative_manifest_sha256"] = settings["negative_manifest"]["sha256"]
    trace["negative_cohort"] = validate_source_windows(rows, "D-negative")
    return rows


def false_publication(gate, root, evidence, trace, confidence, rows):
    arms = {arm: observations(root, evidence[arm], rows, trace[arm]) for arm in ARMS}
    exposure = Fraction(0)
    counts = dict.fromkeys(ARMS, 0)
    outside = dict.fromkeys(ARMS, 0)
    for uid, row in rows.items():
        common = intersect(arms["baseline"][uid][0], arms["candidate"][uid][0])
        exposure += Fraction(sum(b - a for a, b in common), row["sample_rate"] * 3600)
        for arm in ARMS:
            for event in arms[arm][uid][1]:
                start, end = event["source_span"]
                if any(a <= start and end <= b for a, b in common):
                    counts[arm] += 1
                else:
                    outside[arm] += 1
    require(exposure > 0, "No jointly observed non-target exposure")
    hours = float(exposure)
    limit, margin = gate["false_publication"]["max_per_hour"], gate["false_publication"]["B0_noninferiority_margin"]
    require(type(limit) in {int, float} and math.isfinite(limit) and limit >= 0, "Invalid false publication limit")
    require(margin is None or (type(margin) in {int, float} and math.isfinite(margin) and margin >= 0),
            "Invalid false publication noninferiority margin")
    results = {}
    for arm in ARMS:
        count = counts[arm]
        results[arm] = dict(sends=count, uncovered_sends=outside[arm], rate_per_hour=count / hours,
                            upper_per_hour=poisson_rate_upper_bound(count, hours, confidence=confidence))
    joint = 1 - (1 - confidence) / 4
    lo = {arm: poisson_rate_lower_bound(count, hours, confidence=joint) for arm, count in counts.items()}
    hi = {arm: poisson_rate_upper_bound(count, hours, confidence=joint) for arm, count in counts.items()}
    delta = [lo["candidate"] - hi["baseline"], hi["candidate"] - lo["baseline"]]
    absolute = condition(poisson_rate_lower_bound(counts["candidate"], hours, confidence=confidence),
                         results["candidate"]["upper_per_hour"], limit)
    comparative = "undetermined" if margin is None else condition(*delta, margin)
    if any(outside.values()):
        absolute = comparative = "undetermined"
    return dict(hours=hours, arms=results, rate_difference_interval=delta, absolute_limit=limit,
                noninferiority_margin=margin, coverage_complete_for_sends=not any(outside.values()),
                absolute_status=absolute, comparative_status=comparative)


def fixture_regressions(gate, settings, root, evidence, trace):
    fixtures, sha = receipt_json(root, settings["fixtures"])
    require(set(fixtures.values()) == set(gate["deterministic_regressions"]["fixtures"])
            and all(valid_hash(key) for key in fixtures), "Frozen deterministic fixtures do not cover all categories")
    trace["fixtures_sha256"] = sha
    violations = {}
    for arm in ARMS:
        record, digest = receipt_json(root, evidence[arm]["fixture_results"])
        require(record["run_id"] == evidence[arm]["run_id"] and set(record["violated"]) == set(fixtures)
                and all(type(value) is bool for value in record["violated"].values()), "Fixture outcomes differ from frozen scope")
        violations[arm] = {key for key, value in record["violated"].items() if value}
        trace[arm]["fixture_results_sha256"] = digest
    new = len(violations["candidate"] - violations["baseline"])
    return dict(fixtures=len(fixtures), baseline_violations=len(violations["baseline"]),
                candidate_violations=len(violations["candidate"]), new_violations=new)


def decide_critical(gate, policy, policy_sha, evidence, root, result, *,
                    trusted_signers=None, include_custody_statement=False):
    trace = {"gates_sha256": policy_sha}
    prereg, frozen, _, rows = confirmation_inputs(policy_sha, evidence, root, {"trace": trace})
    evaluate_critical(gate, policy, evidence, root, result, prereg, frozen, rows, trace,
                      cohort_scope="D-core", trusted_signers=trusted_signers,
                      include_custody_statement=include_custody_statement)


def bind_dadapt_quality_state(evidence, root, negative_rows, custodian_id, profiles):
    for arm in ARMS:
        run = evidence[arm]
        require(clean(run["operator_id"]) and run["operator_id"] != custodian_id,
                "D-adapt critical custodian is not independent of the run operator")
        sender = indexed(receipt_records(root, run["negative_capture_sources"]["sender_monitor"]), "utterance_id")
        require(sender.keys() == negative_rows.keys() and all(
            item["effective_backend"] == run["environment"]["backend"]
            and item["active_configuration_sha256"] == run["configuration_sha256"]
            and item["active_profile_sha256"] == profiles[arm]
            for item in sender.values()), "D-adapt negative exposure used a different backend or configuration")
        fixtures, _ = receipt_json(root, run["fixture_results"])
        require(fixtures["configuration_sha256"] == run["configuration_sha256"]
                and fixtures["effective_backend"] == run["environment"]["backend"]
                and fixtures["active_profile_sha256"] == profiles[arm]
                and utc_time(run["started_at"]) <= utc_time(fixtures["observed_at"]) <= utc_time(run["completed_at"]),
                "D-adapt fixture outcomes use a different calibration configuration")


def evaluate_critical(gate, policy, evidence, root, result, prereg, frozen, rows, trace, *,
                      cohort_scope, trusted_signers=None, include_custody_statement=False):
    require(cohort_scope in {"D-core", "D-adapt"} and rows
            and all(row["research_role"] == cohort_scope for row in rows.values()),
            "Critical evidence has the wrong confirmation cohort")
    settings = prereg["g04"]
    require(settings["method"] == METHOD and settings["poisson_assumption"] == "independent_stationary_counts"
            and settings["harmful_grouping"] == "pooled_B0_correct",
            "G04 method or negative-count assumption differs from the frozen plan")
    require(gate["critical_subsets"]["metric"] == "candidate minus B0 error rate"
            and gate["harmful_changes"]["denominator"] == "critical-content instances correct in B0"
            and gate["false_publication"]["denominator"] == "observation hours",
            "Unsupported G04 metric or denominator")
    confidence = policy["comparison"]["confidence_level"]
    require(type(confidence) in {int, float} and 0 < confidence < 1, "Invalid G04 confidence")
    rights, rights_sha = receipt_json(root, settings["rights"])
    rights_scope = "G04 confirmation" if cohort_scope == "D-core" else f"G04 {cohort_scope} confirmation"
    require(rights["scope"] == rights_scope and clean(rights["custodian_id"])
            and utc_time(rights["authorized_at"]) <= frozen
            and sorted(rights["critical_audio_sha256"]) == sorted(row["audio_sha256"] for row in rows.values()),
            "Critical audio authorization differs from frozen scope")
    trace["rights_sha256"] = rights_sha
    publications, _ = final_publications(policy, evidence, root, prereg, frozen, rows, trace,
                                         require_run_identity=cohort_scope == "D-adapt")
    critical, pooled_harm, statuses = critical_opportunities(
        gate, settings, root, rows, publications, evidence, trace, confidence)
    negative_rows = negative_sources(settings, root, trace)
    require(not rows.keys() & negative_rows.keys(), "One utterance belongs to both critical and negative cohorts")
    validate_source_windows({**rows, **negative_rows}, "G04 combined scope")
    require(sorted(rights["negative_audio_sha256"]) == sorted(row["audio_sha256"] for row in negative_rows.values()),
            "Negative audio authorization differs from frozen scope")
    if cohort_scope == "D-adapt":
        bind_dadapt_quality_state(evidence, root, negative_rows, rights["custodian_id"],
                                 trace["negative_and_fixture_profile_sha256"])
    negative = false_publication(gate, root, evidence, trace, confidence, negative_rows)
    fixtures = fixture_regressions(gate, settings, root, evidence, trace)
    statuses.extend((negative["absolute_status"], negative["comparative_status"],
                     "pass" if fixtures["new_violations"] <= gate["deterministic_regressions"]["max_new_errors"] else "fail"))
    status = "fail" if "fail" in statuses else "pass" if set(statuses) == {"pass"} else "undetermined"
    result["trace"].update(trace)
    statement = dict(gate="G04", scope=f"{cohort_scope} and D-negative", custodian_id=rights["custodian_id"], binding=trace)
    if include_custody_statement:
        result["custody_statement"] = statement
    missing = []
    if negative["noninferiority_margin"] is None:
        missing.append("frozen B0 noninferiority margin for non-target send rate")
    if not negative["coverage_complete_for_sends"]:
        missing.append("qualify observed sends outside matched coverage")
    if "undetermined" in statuses and not missing:
        missing.append("intervals do not resolve G04 thresholds")
    record = evidence["critical"]
    has_seal = trusted_signers is not None and "custody_seal" in record
    if has_seal:
        verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g04")
    else:
        status = "undetermined"
        missing.append("independently sealed G04 custody evidence and operator trust anchor")
    result.update(status=status, missing=missing,
                  measurement=dict(method=METHOD, confidence=confidence, custody_seal_verified=has_seal,
                                   critical=critical, pooled_harm=pooled_harm, non_target=negative,
                                   deterministic=fixtures))
    return publications


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    gate, = [entry for entry in report["gates"] if entry["id"] == "G04"]
    if "custody_statement" not in gate:
        parser.exit(1, f"G04 custody evidence incomplete: {', '.join(gate['missing'])}\n")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(gate["custody_statement"]))


if __name__ == "__main__":
    main()
