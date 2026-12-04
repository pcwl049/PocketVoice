"""Verify scope-specific declarations for optional features left disabled."""

import argparse
from pathlib import Path

from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import bind_arm, decide, receipt_json, receipt_snapshot
from pv_next_eval import clean, require, utc_time, valid_hash


ARTIFACTS = ("pc_sha256", "android_sha256", "model_archive_sha256")
INVENTORY_KEYS = ("pc", "candidate_apk", "model_archive")
CONTROLS = {
    "G08": ("calibration_enabled",),
    "G09": ("automatic_learning_enabled", "concurrent_auxiliary_compute_enabled"),
}
RUNTIME_IDENTITY = ("pc_instance", "android_instance", "android_boot_id", "device_id")


def decide_disabled(gate, policy, policy_sha, evidence, root, result, *,
                    trusted_signers=None, include_custody_statement=False):
    require(policy["status"] == "frozen", "Freeze the optional feature disposition first")
    gate_id = gate["id"]
    entry = evidence["disabled_features"][gate_id]
    require(not (gate_id == "G08" and "calibration" in evidence),
            "G08 cannot be both disabled and evaluated in this scope")
    prereg, prereg_sha = receipt_json(root, evidence["preregistration"])
    require(prereg["gates_sha256"] == policy_sha, "Disabled feature uses a different frozen policy")
    require(evidence["scope"] in {"D-core", "D-adapt"} and prereg["scope"] == evidence["scope"],
            "Disabled feature uses a different frozen scope")
    candidate = bind_arm("candidate", evidence, prereg, utc_time(prereg["frozen_at"]))
    frozen = prereg["optional_features"][gate_id]
    require(clean(frozen["custodian_id"]) and all(valid_hash(frozen[key]) for key in ARTIFACTS),
            "Freeze the independent optional-feature reviewer and exact PC, APK and model")
    inventory, inventory_sha = receipt_json(root, frozen["inventory"])
    require(all(inventory[artifact]["sha256"] == frozen[key] for key, artifact in zip(ARTIFACTS, INVENTORY_KEYS)),
            "Frozen inventory differs from the optional-feature artifacts")
    if evidence["scope"] == "D-core" and "g06" in prereg:
        require(all(prereg["g06"][key] == frozen[key] for key in ("pc_sha256", "android_sha256")),
                "Optional feature uses different artifacts from the frozen G06 candidate")

    verification, digest = receipt_json(root, entry)
    observations, observations_sha = receipt_json(root, entry["observations"])
    operator = verification["operator_id"]
    require(clean(operator) and operator != frozen["custodian_id"],
            "Disabled feature requires observations and an independent reviewer")
    expected = dict(gate_id=gate_id, scope=evidence["scope"], candidate_id=candidate["id"],
                    configuration_sha256=candidate["configuration_sha256"], enabled=False,
                    operator_id=operator, observations_sha256=observations_sha,
                    **{key: frozen[key] for key in ARTIFACTS})
    require(verification == expected and verification["enabled"] is False,
            "Disabled-feature verification does not match this scope and exact candidate")
    controls = observations["controls"]
    observed_keys = ("gate_id", "scope", "candidate_id", "configuration_sha256", "operator_id", *ARTIFACTS)
    require(observations.keys() == {*observed_keys, *RUNTIME_IDENTITY, "schema_version", "entrypoint",
                                    "checked_at", "run_id", "controls", "runtime_readback"}
            and type(observations["schema_version"]) is int and observations["schema_version"] == 1
            and observations["entrypoint"] == "ordinary_pc_android"
            and all(observations[key] == expected[key] for key in observed_keys)
            and all(clean(observations[key]) for key in RUNTIME_IDENTITY)
            and observations["run_id"] == candidate["run_id"]
            and utc_time(candidate["started_at"]) <= utc_time(observations["checked_at"])
            <= utc_time(candidate["completed_at"])
            and isinstance(controls, dict)
            and set(controls) == set(CONTROLS[gate_id]) and all(value is False for value in controls.values()),
            "Observation does not establish that the exact candidate's optional controls were disabled")
    _, readback = receipt_snapshot(root, observations["runtime_readback"])
    require(readback.strip(), "Runtime readback is missing")
    statement = dict(gate=gate_id, scope="reviewed optional-feature disposition",
                     custodian_id=frozen["custodian_id"], binding=dict(
                         gates_sha256=policy_sha, preregistration_sha256=prereg_sha,
                         inventory_sha256=inventory_sha, disabled_verification_sha256=digest,
                         observations_sha256=observations_sha,
                         runtime_readback_sha256=observations["runtime_readback"]["sha256"],
                         run_id=candidate["run_id"], started_at=candidate["started_at"],
                         completed_at=candidate["completed_at"],
                         verification=verification))
    if include_custody_statement:
        result["custody_statement"] = statement
    if trusted_signers is None or "custody_seal" not in entry:
        result.update(status="undetermined", missing=["Independent seal for the disabled optional feature"])
        return
    verify_custody(root, entry, statement, trusted_signers, namespace="pocketvoice-optional-feature")
    result.update(status="not_applicable", missing=[])
    result["trace"].update(disabled_verification_sha256=digest, preregistration_sha256=prereg_sha,
                           candidate_id=candidate["id"], configuration_sha256=candidate["configuration_sha256"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--gate", choices=CONTROLS, required=True)
    args = parser.parse_args()
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    gate = next(row for row in report["gates"] if row["id"] == args.gate)
    statement = gate.get("custody_statement")
    if statement is None or statement["scope"] != "reviewed optional-feature disposition":
        parser.exit(1, "Missing reviewable disabled-feature observations\n")
    with args.out.open("xb") as output:
        output.write(statement_bytes(statement))


if __name__ == "__main__":
    main()
