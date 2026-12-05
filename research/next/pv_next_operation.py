"""Verify observed ordinary operation for G06 and bind the G01 starting state."""
import argparse
from collections import Counter
from pathlib import Path

from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import confirmation_inputs, decide, final_publications, read_json, receipt
from pv_next_eval import clean, load_jsonl, require, valid_hash


LIMITS = {
    "confirmation": "max_mandatory_per_utterance_confirmations",
    "correction": "max_mandatory_corrections",
    "candidate_selection": "max_mandatory_candidate_selections",
}


def measure_cases(observations, cases, publications, run, limits):
    seen, required, optional = set(), Counter(), Counter()
    published = 0
    for row in observations:
        uid = row["utterance_id"]
        require(uid in cases and uid not in seen, "Unknown or repeated operation observation")
        require(row["run_id"] == run["run_id"] and row["configuration_sha256"] == run["configuration_sha256"]
                and row["audio_sha256"] == publications[uid]["audio_sha256"],
                "Operation observation differs from the measured run or input")
        require(row["outcome"] == publications[uid]["outcome"], "Operation observation differs from the actual display")
        require(isinstance(row["actions"], list), "Missing per-utterance operation ledger")
        seen.add(uid)
        published += row["outcome"] == "published"
        for action in row["actions"]:
            name, mandatory = action["kind"], action["required"]
            require(type(mandatory) is bool and (name in limits or (name == "other" and not mandatory)),
                    "Unclassified or invalid per-utterance operation")
            (required if mandatory else optional)[name] += 1
    require(seen == cases, "Operation observations do not cover every frozen case")
    status = ("fail" if any(required[name] > limit for name, limit in limits.items())
              else "pass" if published else "undetermined")
    return dict(status=status, observed_cases=len(seen), published_cases=published,
                mandatory={name: required[name] for name in limits}, optional=dict(optional))


def decide_operation(gate, policy, policy_sha, evidence, root, result, *,
                     trusted_signers=None, include_custody_statement=False):
    trace = {"gates_sha256": policy_sha}
    prereg, frozen, _, rows = confirmation_inputs(policy_sha, evidence, root, {"trace": trace})
    settings = prereg["g06"]
    case_file, case_sha = read_json(receipt(root, settings["cases"]))
    cases = case_file["utterance_ids"]
    require(isinstance(cases, list) and cases and all(clean(uid) for uid in cases)
            and len(set(cases)) == len(cases) and set(cases) <= rows.keys(),
            "Frozen operation cases must identify unique D-core inputs")
    publications, _ = final_publications(policy, evidence, root, prereg, frozen, rows, trace)
    run, record = evidence["candidate"], evidence["operation"]
    context, context_sha = read_json(receipt(root, record["context"]))
    require(all(context[key] == run[key] for key in ("run_id", "configuration_sha256"))
            and context["startup"] == "ordinary_pc_android" and context["input"] == "physical_microphone"
            and context["display_surface"] == "VRChat",
            "Operation context does not bind the normal product inputs and display")
    require(all(clean(context[key]) for key in ("operator_id", "observer_id"))
            and context["operator_id"] != context["observer_id"] and clean(settings["custodian_id"])
            and context["operator_id"] != settings["custodian_id"],
            "Independent operation observation and custody required")
    require(all(valid_hash(context[key]) for key in ("pc_sha256", "android_sha256"))
            and all(context[key] == settings[key] for key in ("pc_sha256", "android_sha256")),
            "Operation context uses different PC or APK artifacts")
    seconds, history = context["calibration_seconds"], context["personal_history_enabled"]
    require(type(seconds) is int and seconds >= 0 and type(history) is bool,
            "Missing measured initial calibration and history state")
    limits = {name: gate[key] for name, key in LIMITS.items()}
    require(all(type(value) is int and value >= 0 for value in limits.values()), "Invalid G06 thresholds")
    measurement = measure_cases(load_jsonl(receipt(root, record["observations"])), set(cases),
                                publications["candidate"], run, limits)
    status = measurement.pop("status")
    trace.update(operation_cases_sha256=case_sha, operation_context_sha256=context_sha,
                 operation_observations_sha256=record["observations"]["sha256"])
    statement = dict(gate="G06", scope="ordinary operation and initial calibration state",
                     custodian_id=settings["custodian_id"], binding=trace)
    if include_custody_statement:
        result["custody_statement"] = statement
    sealed = trusted_signers is not None and "custody_seal" in record
    missing = []
    if sealed:
        verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g06")
        if status == "undetermined":
            missing.append("No observed VRChat publication within the operation cases")
    else:
        status = "undetermined"
        missing.append("Independently sealed G06 operation evidence and operator trust anchor")
    result["trace"].update(trace)
    result["trace"]["runtime_artifacts"] = {key: context[key] for key in ("pc_sha256", "android_sha256")}
    result.update(status=status, missing=missing, measurement=dict(
        **measurement, custody_seal_verified=sealed, calibration_seconds=seconds,
        personal_history_enabled=history))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    gate = next(row for row in report["gates"] if row["id"] == "G06")
    if "custody_statement" not in gate:
        parser.exit(1, f"G06 evidence incomplete: {', '.join(gate['missing'])}\n")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(gate["custody_statement"]))


if __name__ == "__main__":
    main()
