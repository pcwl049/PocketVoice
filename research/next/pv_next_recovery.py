"""Evaluate a sealed recovery run on the ordinary PC and physical Android pair."""
import argparse
from pathlib import Path

from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import bind_arm, confirmation_inputs, decide, receipt, receipt_json
from pv_next_eval import clean, load_jsonl, require, utc_time, valid_hash


IDENTITY = {"configuration_sha256", "pc_sha256", "android_sha256",
            "android_signer_sha256", "model_manifest_sha256"}
CAPTURE_METHOD = "separate-recovery-captures-v1"
MARKERS = {"private_app_marker_sha256", "local_model_marker_sha256"}


def verify_identity(value):
    require(isinstance(value, dict) and value.keys() == IDENTITY | {"effective_backend"}
            and all(valid_hash(value[key]) for key in IDENTITY) and clean(value["effective_backend"]),
            "Incomplete recovery configuration or artifact identity")


def verify_state_manifest(value):
    require(value.keys() == MARKERS and all(valid_hash(digest) for digest in value.values()),
            "Retained-state manifest must cover private and model data")


def verify_captures(root, row, frozen, used_sources):
    operator, operator_sha = receipt_json(root, row["observation_capture"])
    require(all(operator[key] == row[key] for key in (
        "case", "run_id", "device_id", "operator_id", "entrypoint", "before", "after",
        "observed_at",
    )) and operator["automatic"] is row["automatic"] and operator["generic_mode"] is row["generic_mode"],
            "Operator capture differs from the claimed transition")
    for moment in ("before", "after"):
        state, digest = receipt_json(root, operator["retained_" + moment])
        verify_state_manifest(state)
        require(digest == row[f"retained_{moment}_sha256"], "Retained-state readback differs from the observation")

    probe = row["recovery_probe"]
    display, display_sha = receipt_json(root, probe["display_observation"])
    require(all(display[key] == row[key] for key in ("case", "run_id", "device_id", "observer_id"))
            and display["operator_capture_sha256"] == operator_sha and utc_time(display["observed_at"]) > frozen
            and all(display[key] == probe[key] for key in (
                "observation_id", "audio_sha256", "input", "surface", "outcome", "rendered_text_sha256",
            )), "Independent display observation differs from its recovery case or publication")

    for source in (operator["transition_trace"], display["raw_capture"]):
        path = receipt(root, source)
        require(path.stat().st_size > 0 and source["sha256"] not in used_sources
                and source["sha256"] not in (operator_sha, display_sha),
                "Recovery cases require distinct nonempty original transition and display captures")
        used_sources.add(source["sha256"])


def measure_recovery(root, rows, settings, run, frozen, automatic, manual):
    expected = automatic | manual
    start, targets = settings["candidate"], settings["targets"]
    verify_identity(start)
    require(start["configuration_sha256"] == run["configuration_sha256"],
            "Recovery starts from a different candidate configuration")
    require(targets.keys() == expected, "Frozen recovery targets do not cover the policy")
    for target in targets.values():
        verify_identity(target)
        require(target["android_signer_sha256"] == start["android_signer_sha256"],
                "Recovery targets must preserve the ordinary Android signer")
    require(any(targets["previous version"][key] != start[key] for key in ("pc_sha256", "android_sha256")),
            "Previous-version rollback must name a prior artifact")

    state, state_sha = receipt_json(root, settings["retained_state"])
    verify_state_manifest(state)
    method = settings.get("capture_method")
    require(method in (None, CAPTURE_METHOD), "Unsupported frozen recovery capture method")
    outcomes, proof_ids, captures, used_sources = {}, set(), set(), set()
    for row in rows:
        case = row["case"]
        require(case in expected and case not in outcomes, "Unexpected or repeated recovery case")
        require(row["run_id"] == run["run_id"] and row["before"] == start and utc_time(row["observed_at"]) > frozen,
                "Recovery observation differs from the frozen candidate or run")
        require(row["device_kind"] == "physical_arm64" and row["device_id"] == settings["device_id"]
                and row["entrypoint"] == "ordinary_pc_android",
                "Recovery requires the frozen physical ARM64 device and ordinary entrypoints")
        require(clean(row["operator_id"]) and clean(row["observer_id"])
                and row["operator_id"] != row["observer_id"] and row["operator_id"] != settings["custodian_id"],
                "Independent recovery observation and custody required")
        require(type(row["automatic"]) is bool and type(row["generic_mode"]) is bool
                and row["retained_before_sha256"] == state_sha and valid_hash(row["retained_after_sha256"]),
                "Missing recovery mode or measured state fingerprint")
        capture = row["observation_capture"]
        receipt(root, capture)
        require(capture["sha256"] not in captures, "Recovery cases must have separate original observation captures")
        captures.add(capture["sha256"])
        verify_identity(row["after"])
        probe = row["recovery_probe"]
        identifier = probe["observation_id"]
        require(clean(identifier) and identifier not in proof_ids and valid_hash(probe["audio_sha256"])
                and probe["input"] == "physical_microphone" and probe["surface"] == "VRChat"
                and ((probe["outcome"] == "published" and valid_hash(probe["rendered_text_sha256"]))
                     or (probe["outcome"] == "not_published" and probe["rendered_text_sha256"] is None)),
                "Missing or reused independently observed post-recovery publication")
        proof_ids.add(identifier)
        if method == CAPTURE_METHOD:
            verify_captures(root, row, frozen, used_sources)
        else:
            require("display_observation" not in probe, "Freeze the separate recovery capture method")
        failed = []
        if row["automatic"] != (case in automatic):
            failed.append("wrong recovery control")
        if row["after"] != targets[case] or (case == "generic mode" and not row["generic_mode"]):
            failed.append("unexpected recovery target")
        if row["retained_after_sha256"] != row["retained_before_sha256"]:
            failed.append("retained state changed")
        if probe["outcome"] != "published":
            failed.append("no visible publication after recovery")
        outcomes[case] = dict(usable=not failed, failures=failed)
    require(outcomes.keys() == expected, "Observations do not cover every frozen recovery case")
    return outcomes


def decide_recovery(gate, policy_sha, evidence, root, result, *,
                    trusted_signers=None, include_custody_statement=False):
    trace = {"gates_sha256": policy_sha}
    prereg, frozen, _, _ = confirmation_inputs(policy_sha, evidence, root, {"trace": trace})
    run = bind_arm("candidate", evidence, prereg, frozen)
    settings = prereg["g12"]
    require(clean(settings["device_id"]) and clean(settings["custodian_id"]), "Missing frozen recovery identities")
    automatic, manual = set(gate["auxiliary_module_failures"]), set(gate["rollback_targets"])
    require(gate["auto_fallback_to_usable_path"] is True and automatic == {"timeout", "crash", "fails qualification"}
            and manual == {"previous version", "generic mode"}, "Unsupported recovery requirements")
    record = evidence["recovery"]
    outcomes = measure_recovery(root, load_jsonl(receipt(root, record["observations"])), settings, run, frozen,
                                automatic, manual)
    trace.update(recovery_observations_sha256=record["observations"]["sha256"], candidate_run_id=run["run_id"])
    statement = dict(gate="G12", scope="ordinary physical recovery", custodian_id=settings["custodian_id"],
                     binding=trace)
    if include_custody_statement:
        result["custody_statement"] = statement
    sealed = trusted_signers is not None and "custody_seal" in record
    if sealed:
        verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g12")
    failed = [name for name, observation in outcomes.items() if not observation["usable"]]
    status = ("fail" if failed else "pass") if sealed else "undetermined"
    missing = [f"Recovery failed in {name}" for name in failed] if sealed else [
        "Independently sealed recovery observations and operator trust anchor"]
    result["trace"].update(trace)
    result.update(status=status, missing=missing,
                  measurement=dict(custody_seal_verified=sealed, recovery_cases=outcomes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    gate = next(row for row in report["gates"] if row["id"] == "G12")
    if "custody_statement" not in gate:
        parser.exit(1, f"G12 evidence incomplete: {', '.join(gate['missing'])}\n")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(gate["custody_statement"]))


if __name__ == "__main__":
    main()
