"""Recompute G07 on one frozen target and verify independent custody."""
import argparse
from fractions import Fraction
from pathlib import Path

from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_critical import paired_opportunity_verdicts
from pv_next_decisions import (bind_arm, clusters, confirmation_inputs, decide, final_publications,
                               local_path, read_json, receipt, require_distinct_arms)
from pv_next_eval import clean, edits, load_jsonl, normalize, reference_text, require, score, utc_time
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap


ACOUSTIC = "noise/acoustic adaptation"
TERMINOLOGY = "entities/terminology"
METHOD = "paired-cluster-bootstrap-v1"


def acoustic_counts(evidence, root, prereg, frozen, target_rows, trace):
    ref_root = local_path(root, evidence["reference_root"])
    references = {uid: normalize(reference_text(ref_root, row), "MER")
                  for uid, row in target_rows.items()}
    scores, paths = [], []
    for arm in ("baseline", "candidate"):
        run = bind_arm(arm, evidence, prereg, frozen)
        path = receipt(root, run["targeted_predictions"])
        paths.append(path)
        scores.append(score(target_rows, load_jsonl(path), ref_root)["utterances"])
        trace[arm] = {key: run[key] for key in ("id", "run_id", "configuration_sha256", "started_at")}
        trace[arm]["targeted_predictions_sha256"] = run["targeted_predictions"]["sha256"]
    require(not paths[0].samefile(paths[1]), "Require separate recorded arm predictions")
    for baseline, candidate in zip(*scores, strict=True):
        uid = baseline["utterance_id"]
        require(uid == candidate["utterance_id"], "Unpaired targeted predictions")
        ref = references[uid]
        base_errors, cand_errors = (sum(edits(ref, normalize(item["raw_text"], "MER")))
                                    for item in (baseline, candidate))
        yield uid, base_errors, cand_errors, len(ref)


def terminology_counts(policy, evidence, root, prereg, frozen, target_rows, settings, trace):
    publications, _ = final_publications(policy, evidence, root, prereg, frozen, target_rows, trace,
                                         publication_key="targeted_publication")
    for item, baseline, candidate in paired_opportunity_verdicts(
            settings, root, target_rows, publications, evidence, trace, {"entities"},
            ratings_key="targeted_ratings"):
        yield item["utterance_id"], not baseline, not candidate, 1


def targeted_measurement(totals, prereg, confidence, threshold, screening_floor, min_baseline_errors):
    base_errors, cand_errors, units = map(sum, zip(*totals.values(), strict=True))
    ci = paired_cluster_bootstrap(
        [ClusterTotals(key, base, count, cand, count) for key, (base, cand, count) in totals.items()],
        min_clusters=prereg["min_clusters"], resamples=prereg["resamples"],
        seed=prereg["seed"], confidence=confidence)
    relative = Fraction(base_errors - cand_errors, base_errors) if base_errors else None
    lower, upper = -ci.ci_high_pp, -ci.ci_low_pp
    missing = []
    if relative is None:
        status = "undetermined"
        missing.append("relative benefit requires nonzero baseline errors")
    elif base_errors < min_baseline_errors:
        status = "undetermined"
        missing.append("baseline errors are below the preregistered adequacy floor")
    elif relative < Fraction(str(threshold)) or upper <= 0:
        status = "fail"
    elif lower <= 0:
        status = "undetermined"
        missing.append("paired interval does not establish positive improvement")
    else:
        status = "pass"
    return status, missing, dict(
        baseline_errors=base_errors, candidate_errors=cand_errors, denominator=units,
        baseline_rate=ci.baseline_rate, candidate_rate=ci.candidate_rate,
        relative_error_reduction=float(relative) if relative is not None else None,
        min_relative_error_reduction=threshold, improvement_interval_pp=[lower, upper],
        n_clusters=ci.n_clusters, confidence=ci.confidence, resamples=ci.resamples, seed=ci.seed,
        min_baseline_errors=min_baseline_errors, screening_floor=screening_floor,
        below_recommended_screening_floor=base_errors < screening_floor)


def decide_targeted(gate, policy, policy_sha, evidence, root, result, *,
                    trusted_signers=None, include_custody_statement=False):
    trace = {"gates_sha256": policy_sha}
    prereg, frozen, _, rows = confirmation_inputs(policy_sha, evidence, root, {"trace": trace})
    settings = prereg["g07"]
    target = settings["target"]
    require(settings["method"] == METHOD and target in {ACOUSTIC, TERMINOLOGY},
            "Unsupported preregistered G07 method or target")
    targets = [item["min_point_estimate_relative_error_reduction_fraction"]
               for item in gate["alternatives"] if item["target"] == target]
    require(len(targets) == 1 and type(targets[0]) in {int, float} and 0 < targets[0] <= 1,
            "Invalid G07 point-estimate target")
    confidence = policy["comparison"]["confidence_level"]
    require(confidence == 0.95, "G07 requires a paired 95% interval")
    screening_floor = gate["recommended_min_B0_error_events_per_screening_slice"]
    require(type(screening_floor) is int and screening_floor > 0, "Invalid G07 screening recommendation")
    min_baseline_errors = settings["min_baseline_errors"]
    require(type(min_baseline_errors) is int and min_baseline_errors > 0,
            "G07 needs a preregistered baseline error adequacy floor")
    ids = settings["utterance_ids"]
    require(isinstance(ids, list) and ids and all(clean(uid) and uid in rows for uid in ids)
            and len(set(ids)) == len(ids), "G07 needs distinct frozen D-core target inputs")
    target_rows = {uid: rows[uid] for uid in ids}
    rights, rights_sha = read_json(receipt(root, settings["rights"]))
    require(rights["scope"] == "G07 confirmation" and clean(rights["custodian_id"])
            and utc_time(rights["authorized_at"]) <= frozen
            and sorted(rights["audio_sha256"]) == sorted(row["audio_sha256"] for row in target_rows.values()),
            "G07 authorization differs from frozen target scope")
    trace.update(target=target, rights_sha256=rights_sha)
    require_distinct_arms(policy, evidence)
    if target == ACOUSTIC:
        counts = acoustic_counts(evidence, root, prereg, frozen, target_rows, trace)
        metric = "MER"
    else:
        counts = terminology_counts(policy, evidence, root, prereg, frozen, target_rows, settings, trace)
        metric = "entity opportunity error rate"
    cluster_ids = clusters(rows)
    totals = {}
    observed = set()
    for uid, base, cand, units in counts:
        observed.add(uid)
        values = totals.setdefault(cluster_ids[uid], [0, 0, 0])
        values[0] += base
        values[1] += cand
        values[2] += units
    require(observed == target_rows.keys(), "Every frozen target input needs a scoring opportunity")
    status, missing, measurement = targeted_measurement(
        totals, prereg, confidence, targets[0], screening_floor, min_baseline_errors)
    statement = dict(gate="G07", scope="D-core", custodian_id=rights["custodian_id"], binding=trace)
    record = evidence["targeted"]
    has_seal = trusted_signers is not None and "custody_seal" in record
    if has_seal:
        verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g07")
    else:
        status = "undetermined"
        missing.append("independently sealed G07 custody evidence and operator trust anchor")
    if include_custody_statement:
        result["custody_statement"] = statement
    result["trace"].update(trace)
    result.update(status=status, missing=missing, measurement=dict(
        method=METHOD, metric=metric, custody_seal_verified=has_seal, **measurement))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    result = next(entry for entry in report["gates"] if entry["id"] == "G07")
    if "custody_statement" not in result:
        parser.exit(1, f"G07 custody evidence incomplete: {', '.join(result['missing'])}\n")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(result["custody_statement"]))


if __name__ == "__main__":
    main()
