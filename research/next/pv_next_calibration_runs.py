"""Bind observed R06 calibration runs to a frozen D-adapt confirmation cohort."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from pv_next_calibration_intake import confirmation_cohort
from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import bind_arm, read_json, receipt, receipt_records
from pv_next_eval import RULES, clean, require, utc_time, valid_hash


ARMS = ("baseline", "candidate")
ENV_DIGESTS = {"pc_sha256", "apk_sha256", "model_bundle_sha256", "uncalibrated_settings_sha256"}
ENV_NAMES = {"backend", "input_device_id", "load_id"}
WIZARD_CASES = {"core_finish", "extended_auto_end", "skip", "cancel"}
ALLOWED_EVENTS = {"opened", "finish_available", "finish_chosen", "extension_chosen", "auto_end",
                  "skip_chosen", "cancel_chosen", "required_action", "returned_to_normal"}


def indexed_records(records, field, description):
    indexed = {}
    for record in records:
        key = record[field]
        require(clean(key) and key not in indexed, f"Invalid or duplicate {description}")
        indexed[key] = record
    return indexed


def wizard_durations(records, gate, environment):
    by_case = {}
    terminal = {"core_finish": "finish_chosen", "extended_auto_end": "auto_end",
                "skip": "skip_chosen", "cancel": "cancel_chosen"}
    finish_by_ms = 1000 * gate["may_finish_at_seconds"]
    hard_cap_ms = 1000 * gate["hard_cap_seconds"]
    require(gate["rerecording_loops_allowed"] is False and 0 < finish_by_ms <= hard_cap_ms,
            "Unsupported frozen wizard policy")
    for record in records.values():
        case, events = record["case"], record["events"]
        require(case in WIZARD_CASES and record["environment"] == environment and record["source"] == "observed_wizard",
                "Missing actual wizard observation in the frozen environment")
        kinds = [event["event"] for event in events]
        times = [event["monotonic_ms"] for event in events]
        require(len(events) >= 3 and kinds[0] == "opened" and kinds[-1] == "returned_to_normal"
                and all(type(ms) is int and ms >= 0 for ms in times) and times == sorted(times)
                and times[-1] - times[0] <= hard_cap_ms, "Wizard clock does not cover entry through normal return")
        times = [stamp - times[0] for stamp in times]
        require(set(kinds) <= ALLOWED_EVENTS, "Unexpected wizard event or rerecord request")
        actions = [event["action_id"] for event in events if event["event"] == "required_action"]
        require(all(clean(action) for action in actions) and len(set(actions)) == len(actions),
                "Wizard requires the same action repeatedly")
        one_time = set(kinds) - {"required_action"}
        require(all(kinds.count(kind) == 1 for kind in one_time)
                and set(kinds) & set(terminal.values()) == {terminal[case]}, "Wizard has repeated or conflicting actions")
        require(kinds[-2] == terminal[case], "Wizard work continued after the terminal action")
        if case in {"core_finish", "extended_auto_end"}:
            require("finish_available" in kinds and times[kinds.index("finish_available")] <= finish_by_ms,
                    "Finish was unavailable at the core deadline")
        if case == "core_finish":
            require("extension_chosen" not in kinds and times[-1] <= finish_by_ms
                    and kinds.index("finish_available") < kinds.index("finish_chosen"),
                    "Core wizard did not return within its foreground budget")
        elif case == "extended_auto_end":
            require("extension_chosen" in kinds and times[kinds.index("extension_chosen")] <= finish_by_ms,
                    "Extended wizard lacks timely user opt-in")
        else:
            require("extension_chosen" not in kinds and "required_action" not in kinds
                    and record["new_profile_applied"] is False and type(record["pending_calibration_jobs"]) is int
                    and record["pending_calibration_jobs"] == 0,
                    "Skip or cancel imposed work, activated a profile or left calibration running")
        by_case.setdefault(case, []).append((times[-1], kinds.count("required_action")))
    require(by_case.keys() == WIZARD_CASES, "Missing core finish, extended auto-end, skip or cancel observation")
    return {case: dict(observations=len(trials), min_foreground_ms=min(ms for ms, _ in trials),
                       max_foreground_ms=max(ms for ms, _ in trials),
                       max_required_actions=max(actions for _, actions in trials))
            for case, trials in sorted(by_case.items())}


def profile_catalog(root, source, prefixes, before):
    profiles = indexed_records(receipt_records(root, source), "speaker_id", "calibration speaker")
    require(profiles.keys() == prefixes.keys(), "Profiles do not cover the frozen confirmation speakers")
    for speaker, profile in profiles.items():
        expected_prefix = [list(item) for item in prefixes[speaker]]
        require(profile["used_prefix"] == expected_prefix and utc_time(profile["created_at"]) <= before,
                "Profile changed the authorized allocation or was created after evaluation began")
        receipt(root, profile["snapshot"])
    return {speaker: profile["snapshot"]["sha256"] for speaker, profile in profiles.items()}


def canonical_inputs(root, settings, metadata):
    require(valid_hash(settings["input_conversion_sha256"]), "Missing frozen PCM conversion identity")
    inputs = indexed_records(receipt_records(root, settings["canonical_inputs"]), "utterance_id", "frozen PCM input")
    require(inputs.keys() == metadata.keys(), "Frozen PCM does not cover the confirmation inputs")
    for uid, record in inputs.items():
        source = metadata[uid]
        pcm = record["pcm"]
        require(record["audio_sha256"] == source["audio_identity"] and valid_hash(pcm["sha256"])
                and pcm["format"] in {"s16le", "f32le"}
                and all(type(pcm[key]) is int and pcm[key] > 0 for key in ("rate", "channels", "frames"))
                and abs(pcm["frames"] * 1000 - (source["root_end_ms"] - source["root_start_ms"]) * pcm["rate"]) <= 1000,
                f"{uid}: frozen PCM source or format differs from the confirmation recording")
    return inputs


def bind_runs(root, evidence, prereg, frozen, cohort, metadata, environment, profiles, inputs):
    trace, observations = {}, {}
    for arm in ARMS:
        run = bind_arm(arm, evidence, prereg, frozen)
        require(run["environment"] == environment, "Calibration arms do not share the frozen version and setup")
        require(type(run["calibration_budget_ms"]) is int
                and run["calibration_budget_ms"] == cohort[f"{arm}_calibration_ms"],
                "Run calibration budget differs from the frozen arm")
        run_start = utc_time(run["started_at"])
        run_end = utc_time(run["completed_at"])
        require(run_end > run_start, "Calibration run completed before it started")
        reset = run["state_reset"]
        require(reset["run_id"] == run["run_id"] and reset["source"] == "observed_state_reset"
                and reset["profiles_cleared"] is True and reset["history_disabled"] is True
                and frozen <= utc_time(reset["at"]) <= run_start, "Missing isolated reset before the paired run")
        record = run["observations"]
        samples = indexed_records(receipt_records(root, record), "utterance_id", "calibration input")
        require(samples.keys() == metadata.keys(), "Calibration run omitted or added confirmation inputs")
        for uid, sample in samples.items():
            expected = metadata[uid]
            snapshot = profiles[expected["speaker"]] if arm == "candidate" else None
            terminal = sample["terminal"]
            text_sha = sample["raw_text_sha256"]
            captured = utc_time(sample["input_at"])
            require((terminal == "text" and valid_hash(text_sha)) or
                    (terminal in {"no_text", "failed"} and text_sha is None),
                    f"{uid}: missing measured text, no-text or failure outcome")
            require(sample["run_id"] == run["run_id"] and sample["audio_sha256"] == expected["audio_identity"]
                    and sample["effective_backend"] == environment["backend"]
                    and sample["active_profile_sha256"] == snapshot
                    and utc_time(expected["start"]) <= captured
                    and run_start <= captured <= utc_time(sample["terminal_at"]) <= run_end,
                    f"{uid}: run input, backend or applied profile differs from the frozen arm")
            require(statement_bytes(sample["pre_adaptation_pcm"]) == statement_bytes(inputs[uid]["pcm"]),
                    f"{uid}: observed input differs from the frozen pre-adaptation PCM")
        trace[arm] = {key: run[key] for key in ("id", "run_id", "configuration_sha256", "calibration_budget_ms",
                                                "started_at", "completed_at")}
        trace[arm]["observations_sha256"] = record["sha256"]
        trace[arm]["state_reset"] = reset
        trace[arm]["outcomes"] = {name: sum(row["terminal"] == name for row in samples.values())
                                  for name in ("text", "no_text", "failed")}
        observations[arm] = samples
    require(all(evidence["baseline"][key] != evidence["candidate"][key]
                for key in ("id", "run_id", "configuration_sha256")), "Calibration arm identities were reused")
    return trace, observations


def calibration_run_report(gates_path, evidence_path, *, trusted_signers=None, include_statement=False):
    policy, policy_sha = read_json(gates_path)
    gate, = [item for item in policy["gates"] if item["id"] == "G08"]
    require(policy["status"] == "frozen", "G08 requires frozen gate policy")
    evidence, _ = read_json(evidence_path)
    require(evidence["scope"] == "D-adapt" and type(evidence["schema_version"]) is int
            and evidence["schema_version"] == 1, "Wrong calibration evidence scope or schema")
    disabled = evidence.get("disabled_features", {})
    require(isinstance(disabled, dict), "Disabled-feature declarations must be an object")
    require("G08" not in disabled,
            "G08 cannot have calibration observations and a disabled-feature declaration")
    root = evidence_path.resolve().parent
    prereg, prereg_sha = read_json(receipt(root, evidence["preregistration"]))
    require(prereg_sha == evidence["preregistration"]["sha256"] and prereg["scope"] == "D-adapt"
            and type(prereg["schema_version"]) is int and prereg["schema_version"] == 1
            and prereg["gates_sha256"] == policy_sha and prereg["normalization"] == RULES,
            "Calibration preregistration differs from the frozen policy")
    frozen = utc_time(prereg["frozen_at"])
    settings = prereg["g08"]
    route = settings["primary_route"]
    require(route in {"accuracy", "latency"} and route in gate["routes"], "Missing one frozen G08 primary route")
    environment = settings["environment"]
    require(environment.keys() == ENV_DIGESTS | ENV_NAMES
            and all(valid_hash(environment[key]) for key in ENV_DIGESTS)
            and all(clean(environment[key]) for key in ENV_NAMES), "Invalid common calibration environment")
    cohort, metadata, prefixes, targets = confirmation_cohort(
        receipt(root, settings["metadata"]), receipt(root, settings["confirmation_manifest"]),
        settings["budget_ms"], expected_path=receipt(root, settings["cohort_binding"]))
    record = evidence["calibration"]
    inputs = canonical_inputs(root, settings, metadata)
    profiles = profile_catalog(root, record["profiles"], prefixes, utc_time(evidence["candidate"]["started_at"]))
    wizard = indexed_records(receipt_records(root, record["wizard"]), "trial_id", "wizard trial")
    wizard_metrics = wizard_durations(wizard, gate, environment)
    trace, observations = bind_runs(root, evidence, prereg, frozen, cohort, metadata, environment, profiles, inputs)
    custodian_id = settings["custodian_id"]
    require(clean(custodian_id), "Missing independent calibration custodian")
    operators = {arm: evidence[arm].get("operator_id") for arm in ARMS}
    require(all(clean(operator) and operator != custodian_id for operator in operators.values()),
            "G08 custodian must be independent of the identified run operators")
    statement = dict(gate="G08", scope="D-adapt paired calibration and wizard observations",
                     custodian_id=custodian_id, binding=dict(
                         gates_sha256=policy_sha, preregistration_sha256=prereg_sha, cohort=cohort,
                         primary_route=route, environment=environment, arms=trace, operators=operators,
                         observations_sha256={key: record[key]["sha256"] for key in ("profiles", "wizard")}))
    accuracy = None
    if "accuracy" in record:
        from pv_next_calibration_accuracy import accuracy_spec

        require(route == "accuracy", "Accuracy transcripts do not match the frozen primary route")
        accuracy = accuracy_spec(policy, settings, record, root, cohort, targets)
        statement["binding"]["prediction_sha256"] = {arm: record["accuracy"][arm]["sha256"] for arm in ARMS}
    latency = None
    if "latency" in record:
        from pv_next_calibration_latency import TIMING_SOURCES, latency_spec
        from pv_next_critical import evaluate_critical

        require(route == "latency", "Timing observations do not match the frozen primary route")
        latency = latency_spec(policy, gate, settings, record["latency"], root, cohort, targets, inputs)
        critical_gate, = [item for item in policy["gates"] if item["id"] == "G04"]
        # The zero-minute arm is the comparison baseline for this same-version experiment.
        critical_policy = dict(policy, comparison=dict(policy["comparison"], baseline=evidence["baseline"]["id"]))
        negative_profile = profiles[prereg["g04"]["candidate_probe_profile_speaker"]]
        quality_trace = dict(gates_sha256=policy_sha, preregistration_sha256=prereg_sha,
                             split_hash=cohort["split_hash"],
                             calibration_pair_sha256=sha256(statement_bytes(trace)).hexdigest(),
                             negative_and_fixture_profile_sha256=dict(baseline=None, candidate=negative_profile))
        critical = {"trace": {}}
        publications = evaluate_critical(critical_gate, critical_policy, evidence, root, critical,
                                         prereg, frozen, targets, quality_trace, cohort_scope="D-adapt",
                                         trusted_signers=trusted_signers, include_custody_statement=True)
        statement["binding"]["latency_evidence"] = {
            "timing_sha256": {arm: record["latency"]["timing"][arm]["sha256"] for arm in ARMS},
            "source_sha256": {arm: {kind: record["latency"]["sources"][arm][kind]["sha256"] for kind in TIMING_SOURCES}
                              for arm in ARMS},
            "prediction_sha256": {arm: record["latency"]["predictions"][arm]["sha256"] for arm in ARMS},
            "critical_statement_sha256": sha256(statement_bytes(critical["custody_statement"])).hexdigest(),
        }
    sealed = trusted_signers is not None and "custody_seal" in record
    if sealed:
        verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g08")
    result = dict(status="run_evidence_bound" if sealed else "pending_independent_custody",
                  scope="D-adapt", primary_route=route, cohort=cohort, wizard=wizard_metrics,
                  case_count=len(metadata), custody_seal_verified=sealed, gate_decision=None)
    if sealed and accuracy is not None:
        from pv_next_calibration_accuracy import score_accuracy

        decision, missing, measurement = score_accuracy(accuracy, root, targets, metadata, observations)
        result.update(gate_decision=decision, missing=missing, accuracy=measurement)
    if sealed and latency is not None:
        from pv_next_calibration_latency import score_latency

        decision, measurement = score_latency(latency, root, evidence, targets, metadata,
                                              observations, publications, critical)
        missing = []
        if decision == "undetermined":
            missing.extend(measurement["critical_missing"])
            if measurement["quality_status"] == "undetermined":
                missing.append("same-pair MER interval does not resolve G02")
            if measurement["timing_status"] == "undetermined":
                missing.append("paired stable-text P95 evidence does not resolve G08")
        result.update(gate_decision=decision, latency=measurement, missing=missing)
    if include_statement:
        result["custody_statement"] = statement
        if latency is not None:
            result["critical_custody_statement"] = critical["custody_statement"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gates", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--trusted-signers", type=Path)
    parser.add_argument("--custody-statement", type=Path, help="Write the canonical statement for independent signing")
    parser.add_argument("--critical-custody-statement", type=Path, help="Write the same-pair G04 statement for G08 latency")
    args = parser.parse_args()
    try:
        report = calibration_run_report(args.gates, args.evidence, trusted_signers=args.trusted_signers,
                                        include_statement=bool(args.custody_statement or args.critical_custody_statement))
        if args.critical_custody_statement is not None:
            critical_data = statement_bytes(report["critical_custody_statement"])
            with args.critical_custody_statement.open("xb") as stream:
                stream.write(critical_data)
        if args.custody_statement is not None:
            with args.custody_statement.open("xb") as stream:
                stream.write(statement_bytes(report["custody_statement"]))
        report.pop("custody_statement", None)
        report.pop("critical_custody_statement", None)
    except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
        parser.exit(2, f"G08 calibration evidence refused: {exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
