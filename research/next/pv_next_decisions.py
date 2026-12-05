"""Offline gate ledger. Recompute G02 from paired raw files; never a release verdict.

Evidence JSON v1: record {schema_version, scope, preregistration, manifest,
reference_root, baseline, candidate, quality, disabled_features}. File receipts are
{path, sha256}, relative to the evidence file; the reference root is a directory.
Preregistration binds gates_sha256, split_hash, normalization, min_clusters,
resamples, seed, frozen_at, and per-arm id + configuration_sha256. Arms also
declare kind=measured, run_id, started_at, and predictions (a file receipt).
Formal G02 additionally binds completed runs, actual runtime assets, authorization
and the independent custodian's signature.
"""
import argparse
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path

from pv_next_eval import (RULES, clean, duplicate_keys, edits, invalid_constant,
                          normalize, parse_jsonl, reference_text, require, score,
                          utc_time, valid_hash, validate_manifest)
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap


def read_json(path):
    data = path.read_bytes()
    return parse_json_bytes(data), hashlib.sha256(data).hexdigest()


def parse_json_bytes(data):
    value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=duplicate_keys,
                       parse_constant=invalid_constant)
    require(isinstance(value, dict), "expected a JSON object")
    return value


def local_path(root, name):
    require(clean(name), "expected a relative evidence path")
    path = Path(name)
    require(not path.is_absolute() and not path.drive and ".." not in path.parts,
            "evidence path must be relative and remain under the evidence directory")
    path = (root / path).resolve(strict=True)
    require(path.is_relative_to(root), "evidence path escaped the evidence directory")
    return path


def receipt(root, record):
    path = local_path(root, record["path"])
    require(valid_hash(record.get("sha256")), "file receipt needs lowercase SHA-256")
    with path.open("rb") as file:
        actual = hashlib.file_digest(file, "sha256").hexdigest()
    require(actual == record["sha256"], "file receipt SHA-256 mismatch")
    return path


def receipt_snapshot(root, record):
    path = local_path(root, record["path"])
    require(valid_hash(record.get("sha256")), "file receipt needs lowercase SHA-256")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == record["sha256"], "file receipt SHA-256 mismatch")
    return path, data


def receipt_records(root, record):
    path, data = receipt_snapshot(root, record)
    return parse_jsonl((line.decode("utf-8") for line in data.splitlines()), path.name)


def receipt_json(root, record):
    _, data = receipt_snapshot(root, record)
    return parse_json_bytes(data), record["sha256"]


def classify(low, high, maximum):
    require(all(type(v) in {int, float} and math.isfinite(v)
                for v in (low, high, maximum)) and low <= high and maximum >= 0,
            "invalid delta percentage-point bounds")
    return "pass" if high <= maximum else "fail" if low > maximum else "undetermined"


def clusters(rows):
    """Connected components prevent dependent derivatives or speakers inflating N."""
    parents = {uid: uid for uid in rows}
    owners = {}

    def find(uid):
        while parents[uid] != uid:
            parents[uid] = parents[parents[uid]]
            uid = parents[uid]
        return uid

    for uid, row in sorted(rows.items()):
        speakers = row["true_speaker_id"]
        if isinstance(speakers, str):
            speakers = [speakers]
        for kind, value in (
            ("recording", row["original_recording_id"]),
            ("recording", row["parent_recording_id"]),
            ("audio", row["audio_sha256"]),
            ("audio", row["original_audio_sha256"]),
            ("session", row["session_id"]),
            ("dialogue", row["dialogue_pair_id"]),
            ("group", row["split_group_id"]),
            *(("speaker", speaker) for speaker in speakers),
        ):
            if value is not None:
                a, b = sorted((find(uid), find(owners.setdefault((kind, value), uid))))
                parents[b] = a
    return {uid: find(uid) for uid in rows}


def validate_source_windows(rows, scope):
    """Reject repeated audio and overlapping source or parent recording windows."""
    seen_audio = set()
    speakers = set()
    source_windows = {}
    lineage = {}
    languages = {}

    def root(identity):
        while identity in lineage:
            identity = lineage[identity]
        return identity

    for row in rows.values():
        original = ("recording", row["original_recording_id"])
        aliases = [("digest", row["original_audio_sha256"])]
        if row["parent_recording_id"] is not None:
            aliases.append(("recording", row["parent_recording_id"]))
        for alias in aliases:
            base, other = root(original), root(alias)
            if base != other:
                lineage[other] = base

    for row in rows.values():
        audio = row["audio_sha256"]
        require(audio not in seen_audio, f"{scope} contains duplicate audio")
        seen_audio.add(audio)
        people = row["true_speaker_id"]
        speakers.update([people] if isinstance(people, str) else people)
        rate = row["sample_rate"]
        window = Fraction(row["start_sample"], rate), Fraction(row["end_sample"], rate)
        source_windows.setdefault(root(("recording", row["original_recording_id"])), []).append(window)
        language = "+".join(sorted(row["language_tags"]))
        languages[language] = languages.get(language, 0) + 1
    for windows in source_windows.values():
        end = Fraction(0)
        for start, stop in sorted(windows):
            require(start >= end, f"{scope} overlaps a source or parent recording window")
            end = stop
    return {"original_segments": len(rows), "canonical_speakers": len(speakers), "language_counts": languages}


def validate_core_cohort(rows):
    """Enforce the section 6.1 D-core floor on distinct source windows and speakers."""
    # Historical model comparison (3c3cb61) did not retain its 120 AISHELL test IDs.
    require(not any(row["source_split"].casefold() == "test" and
                    (row["dataset_name"].casefold() in {"aishell_1", "aishell-1", "aishell1"}
                     or row["archive_name"] == "data_aishell.tgz")
                    for row in rows.values()), "Historical AISHELL-1 test is excluded from D-core")
    cohort = validate_source_windows(rows, "D-core")
    require(len(rows) >= 1000, "D-core requires at least 1000 original source segments")
    require(cohort["canonical_speakers"] >= 30, "D-core requires at least 30 canonical speakers")
    return cohort


def confirmation_inputs(policy_sha, evidence, root, result):
    require(evidence["scope"] == "D-core", "Confirmation requires D-core, not D-dev")
    prereg, prereg_sha = receipt_json(root, evidence["preregistration"])
    result["trace"]["preregistration_sha256"] = prereg_sha
    require(type(prereg.get("schema_version")) is int and prereg["schema_version"] == 1
            and prereg["scope"] == "D-core", "unsupported confirmation preregistration")
    require(prereg["gates_sha256"] == policy_sha and prereg["normalization"] == RULES,
            "preregistered gates or normalization mismatch")
    require(prereg["split_hash"] and valid_hash(prereg["split_hash"]),
            "missing valid preregistered split hash")
    require(clean(prereg["frozen_at"]), "preregistration freeze time required")
    frozen = utc_time(prereg["frozen_at"])
    manifest_path, data = receipt_snapshot(root, evidence["manifest"])
    manifest, split_hash = validate_manifest(list(parse_jsonl(
        (line.decode("utf-8") for line in data.splitlines()), manifest_path.name)))
    require(split_hash == prereg["split_hash"], "frozen split hash mismatch")
    result["trace"].update(split_hash=split_hash, manifest_sha256=evidence["manifest"]["sha256"])
    selected = {uid: row for uid, row in manifest.items()
                if row["split"] == "confirmation" and row["research_role"] == "D-core"}
    require(set(map(frozenset, (row["language_tags"] for row in selected.values()))) ==
            {frozenset({"zh"}), frozenset({"en"}), frozenset({"zh", "en"})},
            "D-core must cover Chinese, English and code-switching")
    result["trace"]["cohort"] = validate_core_cohort(selected)
    return prereg, frozen, manifest_path, selected


def bind_arm(arm, evidence, prereg, frozen):
    run = evidence[arm]
    binding = prereg[arm]
    require(run["kind"] == "measured" and clean(run["run_id"]) and clean(run["id"]),
            f"{arm}: measured run identity missing")
    require(run["id"] == binding["id"] and valid_hash(run["configuration_sha256"])
            and run["configuration_sha256"] == binding["configuration_sha256"],
            f"{arm}: run configuration differs from preregistration")
    require(utc_time(run["started_at"]) > frozen,
            f"{arm}: run does not follow preregistration freeze")
    return run


def require_distinct_arms(policy, evidence):
    require(evidence["baseline"]["id"] == policy["comparison"]["baseline"], "wrong comparison baseline")
    require(all(evidence["baseline"][key] != evidence["candidate"][key]
                for key in ("run_id", "id", "configuration_sha256")),
            "baseline and candidate identities are not distinct")


def final_publications(policy, evidence, root, prereg, frozen, rows, trace, *,
                       publication_key="final_publication", require_run_identity=False):
    """Check per-arm display observations, including explicit no-publication outcomes."""
    require_distinct_arms(policy, evidence)
    publications, endings, paths = {}, [], []
    for arm in ("baseline", "candidate"):
        run = bind_arm(arm, evidence, prereg, frozen)
        start = utc_time(run["started_at"])
        end = utc_time(run["completed_at"])
        require(end > start, f"{arm}: invalid capture interval")
        require(run["publication_source"] == "observed_display", f"{arm}: displayed text capture required")
        endings.append(end)
        publication = run[publication_key]
        source, data = receipt_snapshot(root, publication)
        paths.append(source)
        values = {}
        for item in parse_jsonl((line.decode("utf-8") for line in data.splitlines()), source.name):
            uid = item["utterance_id"]
            require(uid in rows and uid not in values, f"{arm}: unknown or duplicate publication input")
            require(item["audio_sha256"] == rows[uid]["audio_sha256"], f"{arm}: publication audio mismatch")
            if require_run_identity:
                require(item["run_id"] == run["run_id"] and item["configuration_sha256"] == run["configuration_sha256"]
                        and start <= utc_time(item["observed_at"]) <= end
                        and (item["outcome"] == "not_published" or clean(item["publication_id"])),
                        f"{arm}: publication does not belong to the current measured run")
            visible = item["published_text"]
            require(isinstance(visible, str) and
                    ((item["outcome"] == "published" and bool(visible.strip())) or
                     (item["outcome"] == "not_published" and visible == "")),
                    f"{arm}: expected displayed text or explicit no-publication outcome")
            values[uid] = item
        require(set(values) == set(rows), f"{arm}: expected final publication for every selected input")
        trace[arm] = dict(run_id=run["run_id"], id=run["id"],
                          configuration_sha256=run["configuration_sha256"],
                          started_at=run["started_at"], completed_at=run["completed_at"],
                          publication_source=run["publication_source"],
                          final_publication_sha256=publication["sha256"])
        publications[arm] = values
    require(not paths[0].samefile(paths[1]), "Require separate recorded arm publications")
    return publications, max(endings)


def quality_custody(evidence, prereg, frozen, selected, root, result, trusted_signers, include_custody_statement):
    if "g02" not in prereg or "quality" not in evidence:
        result["missing"].append("frozen G02 rights, runtime assets and independent custody")
        return False

    from pv_next_confirmation_blind import verify_custody

    settings = prereg["g02"]
    rights, rights_sha = receipt_json(root, settings["rights"])
    require(rights["scope"] == "G02 confirmation" and clean(rights["custodian_id"])
            and utc_time(rights["authorized_at"]) <= frozen
            and sorted(rights["audio_sha256"]) == sorted(row["audio_sha256"] for row in selected.values()),
            "G02 authorization differs from the frozen audio scope")
    keys = {"pc_sha256", "android_sha256", "model_archive_sha256"}
    trace = result["trace"]
    runs = {}
    for arm in ("baseline", "candidate"):
        run = evidence[arm]
        assets = settings["artifacts"][arm]
        require(isinstance(assets, dict) and assets.keys() == keys and all(valid_hash(value) for value in assets.values())
                and run["quality_artifacts"] == assets, f"{arm}: G02 runtime assets differ from preregistration")
        require(clean(run["operator_id"]) and run["operator_id"] != rights["custodian_id"],
                f"{arm}: G02 needs an operator independent of the custodian")
        require(utc_time(run["completed_at"]) > utc_time(run["started_at"]), f"{arm}: invalid G02 run interval")
        runs[arm] = dict(trace[arm], started_at=run["started_at"], completed_at=run["completed_at"],
                         operator_id=run["operator_id"], runtime_assets=assets)
    binding = {key: trace[key] for key in ("gates_sha256", "preregistration_sha256", "split_hash", "manifest_sha256")}
    binding.update(rights_sha256=rights_sha, **runs)
    statement = dict(schema_version=1, gate="G02", scope="D-core", custodian_id=rights["custodian_id"], binding=binding)
    if include_custody_statement:
        result["custody_statement"] = statement
    record = evidence["quality"]
    if trusted_signers is None or "custody_seal" not in record:
        result["missing"].append("independently sealed G02 predictions and operator trust anchor")
        return False
    verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g02")
    trace.update(rights_sha256=rights_sha, custodian_id=rights["custodian_id"], **runs)
    return True


def quality(gate, policy, policy_sha, evidence, root, result, *, trusted_signers=None, include_custody_statement=False):
    prereg, frozen, _, selected = confirmation_inputs(policy_sha, evidence, root, result)
    require_distinct_arms(policy, evidence)
    cluster = clusters(selected)
    minimum = prereg["min_clusters"]
    require(type(minimum) is int and minimum >= 2 and len(set(cluster.values())) >= minimum,
            "Not enough independent clusters for the frozen G02 plan")
    predictions = {}
    for arm in ("baseline", "candidate"):
        run = bind_arm(arm, evidence, prereg, frozen)
        predictions[arm] = receipt_snapshot(root, run["predictions"])
        result["trace"][arm] = {k: run[k] for k in ("run_id", "id", "configuration_sha256")}
        result["trace"][arm].update(predictions_sha256=run["predictions"]["sha256"])
    require(not predictions["baseline"][0].samefile(predictions["candidate"][0]),
            "G02 requires separate recorded arm predictions")
    if not quality_custody(evidence, prereg, frozen, selected, root, result, trusted_signers, include_custody_statement):
        return

    ref_root = local_path(root, evidence["reference_root"])
    scores = {arm: score(selected, parse_jsonl((line.decode("utf-8") for line in raw.splitlines()), path.name), ref_root)
              for arm, (path, raw) in predictions.items()}
    totals = {}
    for left, right in zip(scores["baseline"]["utterances"], scores["candidate"]["utterances"], strict=True):
        uid = left["utterance_id"]
        require(uid == right["utterance_id"], "unpaired score IDs")
        ref = normalize(reference_text(ref_root, selected[uid]), "MER")
        require(ref, "MER needs a nonempty denominator")
        values = totals.setdefault(cluster[uid], [0, 0, 0, 0])
        for index, scored in enumerate((left, right)):
            hyp = normalize(scored["raw_text"], "MER")
            values[index * 2] += sum(edits(ref, hyp))
            values[index * 2 + 1] += len(ref)

    ci = paired_cluster_bootstrap(
        [ClusterTotals(k, *v) for k, v in totals.items()],
        min_clusters=prereg["min_clusters"], resamples=prereg["resamples"],
        seed=prereg["seed"], confidence=policy["comparison"]["confidence_level"],
    )
    maximum = gate["max_delta_percentage_points"]
    outcome = classify(ci.ci_low_pp, ci.ci_high_pp, maximum)
    result["measurement"] = {"metric": gate["metric"], "units": "percentage_points",
                             "low": ci.ci_low_pp, "high": ci.ci_high_pp,
                             "point": ci.point_difference_pp, "maximum": maximum,
                             "n_clusters": ci.n_clusters, "confidence": ci.confidence,
                             "seed": ci.seed, "resamples": ci.resamples,
                             "baseline_rate": ci.baseline_rate, "candidate_rate": ci.candidate_rate,
                             "slices": {arm: scored["metrics"] for arm, scored in scores.items()},
                             "custody_seal_verified": True}
    result["status"] = outcome
    if outcome == "undetermined":
        result["missing"].append("interval does not resolve threshold")


def decide_zero_calibration(policy, indexed, result):
    gate = next(item for item in policy["gates"] if item["id"] == "G01")
    required = {f"G{i:02}" for i in range(2, 7)}
    if (policy["status"] != "frozen" or set(gate["required_gates"]) != required
            or type(gate["calibration_seconds"]) is not int or gate["calibration_seconds"] != 0
            or gate["personal_history_enabled"] is not False):
        result["missing"].append("Frozen zero-calibration policy and G02–G06 dependencies")
        return
    operation = indexed["G06"]
    measurement = operation.get("measurement", {})
    if not measurement.get("custody_seal_verified"):
        result["missing"].append("Sealed ordinary operating state from G06")
        return
    conditions = {name: measurement[name] for name in ("calibration_seconds", "personal_history_enabled")}
    dependencies = {name: indexed[name]["status"] for name in sorted(required)}
    result["measurement"] = dict(**conditions, dependencies=dependencies)
    result["trace"]["operation_context_sha256"] = operation["trace"]["operation_context_sha256"]
    quality = indexed["G02"]
    if quality.get("measurement", {}).get("custody_seal_verified"):
        assets = quality["trace"]["candidate"]["runtime_assets"]
        if any(assets[key] != operation["trace"]["runtime_artifacts"][key]
               for key in ("pc_sha256", "android_sha256")):
            result["missing"].append("G02 and G06 must use the same candidate PC and APK")
            return
    if conditions != {"calibration_seconds": 0, "personal_history_enabled": False}:
        result.update(status="fail", missing=["Candidate ran with calibration or personal history"])
    elif "fail" in dependencies.values():
        result.update(status="fail", missing=["A required G02–G06 gate failed"])
    elif all(status == "pass" for status in dependencies.values()):
        result["status"] = "pass"
    else:
        result["missing"].append("All required G02–G06 gates must pass for the same evidence")


def decide(gates_path, evidence_path=None, trusted_signers=None, *, include_custody_statement=False):
    policy, policy_sha = read_json(gates_path)
    require(type(policy.get("schema_version")) is int and policy["schema_version"] == 1,
            "unsupported gate config")
    gates = policy["gates"]
    require(len(gates) == 12 and {g["id"] for g in gates} ==
            {f"G{i:02}" for i in range(1, 13)}, "unexpected gate IDs")
    evidence, evidence_sha = (None, None) if evidence_path is None else read_json(evidence_path)
    if evidence is not None:
        require(type(evidence.get("schema_version")) is int and evidence["schema_version"] == 1
                and clean(evidence.get("scope")), "unsupported or unscoped decision evidence")
    ledger = []
    for gate in gates:
        gate_id = gate["id"]
        result = dict(id=gate_id, goal=gate["goal"], status="undetermined", missing=[],
                      trace={"gates_sha256": policy_sha})
        ledger.append(result)
        if evidence_sha:
            result["trace"]["evidence_sha256"] = evidence_sha
        if gate_id == "G01":
            continue  # Evaluate after the dependent gates.
        if gate_id == "G02":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy")
            if gate.get("metric") != "candidate minus B0 MER" or gate.get("decision_statistic") != "upper confidence bound":
                result["missing"].append("supported G02 metric domain and interval direction")
            if evidence is None:
                result["missing"].append("frozen D-core manifest, preregistration and paired measured raw predictions")
            elif evidence["scope"] != "D-core":
                result["missing"].append("confirmation D-core evidence; development data cannot qualify")
            if not result["missing"]:
                try:
                    quality(gate, policy, policy_sha, evidence, evidence_path.resolve().parent, result,
                            trusted_signers=trusted_signers, include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G02 evidence incomplete or invalid: {exc}")
        elif gate_id == "G03":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy")
            if evidence is None or evidence["scope"] != "D-core" or "blind_review" not in evidence:
                result["missing"].append("independent D-core blind packet, sealed reviews and frozen strata")
            if not result["missing"]:
                from pv_next_confirmation_blind import decide_blind_review
                try:
                    decide_blind_review(gate, policy, policy_sha, evidence, evidence_path.resolve().parent,
                                        result, trusted_signers=trusted_signers,
                                        include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G03 evidence incomplete or invalid: {exc}")
        elif gate_id == "G04":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy")
            if evidence is None or evidence["scope"] != "D-core" or "critical" not in evidence:
                result["missing"].append("frozen critical opportunities, paired observed negative exposure and fixture outcomes")
            if not result["missing"]:
                from pv_next_critical import decide_critical
                try:
                    decide_critical(gate, policy, policy_sha, evidence, evidence_path.resolve().parent,
                                    result, trusted_signers=trusted_signers,
                                    include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G04 evidence incomplete or invalid: {exc}")
        elif gate_id == "G05":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy and normal load")
            if evidence is None or evidence["scope"] != "D-core" or "response" not in evidence:
                result["missing"].append("paired microphone clocks, PC stable and send events, and VRChat display evidence")
            if not result["missing"]:
                from pv_next_response import decide_response
                try:
                    decide_response(gate, policy, policy_sha, evidence, evidence_path.resolve().parent,
                                    result, trusted_signers=trusted_signers,
                                    include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G05 evidence incomplete or invalid: {exc}")
        elif gate_id == "G06":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy")
            if evidence is None or evidence["scope"] != "D-core" or "operation" not in evidence:
                result["missing"].append("sealed ordinary operation context and per-utterance observations")
            if not result["missing"]:
                from pv_next_operation import decide_operation
                try:
                    decide_operation(gate, policy, policy_sha, evidence, evidence_path.resolve().parent,
                                     result, trusted_signers=trusted_signers,
                                     include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G06 evidence incomplete or invalid: {exc}")
        elif gate_id == "G07":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy")
            if evidence is None or evidence["scope"] != "D-core" or "targeted" not in evidence:
                result["missing"].append("frozen targeted D-core inputs and sealed paired results")
            if not result["missing"]:
                from pv_next_targeted import decide_targeted
                try:
                    decide_targeted(gate, policy, policy_sha, evidence, evidence_path.resolve().parent,
                                    result, trusted_signers=trusted_signers,
                                    include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G07 evidence incomplete or invalid: {exc}")
        elif gate_id == "G08" and evidence and evidence["scope"] == "D-adapt" and "calibration" in evidence:
            from pv_next_calibration_runs import calibration_run_report

            try:
                report = calibration_run_report(gates_path, evidence_path, trusted_signers=trusted_signers,
                                                include_statement=include_custody_statement)
                result["measurement"] = {key: value for key, value in report.items()
                                         if key not in {"gate_decision", "missing", "custody_statement",
                                                        "critical_custody_statement"}}
                if "custody_statement" in report:
                    result["custody_statement"] = report["custody_statement"]
                if "critical_custody_statement" in report:
                    result["critical_custody_statement"] = report["critical_custody_statement"]
                if report["gate_decision"] is not None:
                    result.update(status=report["gate_decision"], missing=report["missing"])
                else:
                    if not report["custody_seal_verified"]:
                        result["missing"].append("independently sealed calibration runs and wizard observations")
                    result["missing"].append(f"verified result on the frozen {report['primary_route']} route")
            except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                result["missing"].append(f"G08 evidence incomplete or invalid: {exc}")
        elif gate_id == "G10":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy")
            if evidence is None or evidence["scope"] != "D-core" or "stability" not in evidence:
                result["missing"].append("sealed commitment and independent OSC observations across G10 boundaries")
            if not result["missing"]:
                from pv_next_stability import decide_stability
                try:
                    decide_stability(gate, policy_sha, evidence, evidence_path.resolve().parent, result,
                                     trusted_signers=trusted_signers,
                                     include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G10 evidence incomplete or invalid: {exc}")
        elif gate_id == "G11":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy and resource caps")
            if evidence is None or evidence["scope"] != "D-core" or "resources" not in evidence:
                result["missing"].append("sealed sustained input, resource samples, and terminal queue observations")
            if not result["missing"]:
                from pv_next_bounded import decide_bounded
                try:
                    decide_bounded(gate, policy, policy_sha, evidence, evidence_path.resolve().parent, result,
                                   trusted_signers=trusted_signers,
                                   include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G11 evidence incomplete or invalid: {exc}")
        elif gate_id == "G12":
            if policy["status"] != "frozen":
                result["missing"].append("frozen gate policy")
            if evidence is None or evidence["scope"] != "D-core" or "recovery" not in evidence:
                result["missing"].append("sealed physical fallback, previous-version and generic-mode recovery observations")
            if not result["missing"]:
                from pv_next_recovery import decide_recovery
                try:
                    decide_recovery(gate, policy_sha, evidence, evidence_path.resolve().parent, result,
                                    trusted_signers=trusted_signers,
                                    include_custody_statement=include_custody_statement)
                except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
                    result["missing"].append(f"G12 evidence incomplete or invalid: {exc}")
        else:
            # A report can omit an explicitly disabled optional feature for this
            # exact candidate/scope, but no unsupported gate can earn a pass.
            disabled = evidence.get("disabled_features", {}) if evidence else {}
            if gate_id in {"G08", "G09"} and isinstance(disabled, dict) and gate_id in disabled:
                from pv_next_optional_feature import decide_disabled

                try:
                    decide_disabled(gate, policy, policy_sha, evidence, evidence_path.resolve().parent, result,
                                    trusted_signers=trusted_signers,
                                    include_custody_statement=include_custody_statement)
                    continue
                except (KeyError, OSError, TypeError, ValueError) as exc:
                    result["missing"].append(f"invalid scope-specific disabled-feature evidence: {exc}")
            result["missing"].append("sealed same-version calibration runs or reviewed disabled disposition"
                                     if gate_id == "G08" else "gate-specific verified evidence and decision adapter")
    indexed = {row["id"]: row for row in ledger}
    decide_zero_calibration(policy, indexed, indexed["G01"])
    return {"schema_version": 1, "scope": evidence["scope"] if evidence else None,
            "gate_policy_status": policy["status"], "release_claim": None, "gates": ledger}


def add_commands(sub):
    gate = sub.add_parser("gate")
    gate.add_argument("--gates", required=True, type=Path)
    gate.add_argument("--trusted-signers", type=Path, help="Operator-supplied SSH allowed-signers file for custody")
    source = gate.add_mutually_exclusive_group()
    source.add_argument("--evidence", type=Path)
    source.add_argument("--run", type=Path, help="run directory with optional gate_evidence.json")
    report = sub.add_parser("report")
    report.add_argument("--runs", required=True, type=Path)
    report.add_argument("--out", type=Path)


def evaluate(args):
    if args.task == "gate":
        evidence = args.evidence
        if args.run:
            require(args.run.is_dir(), "run directory not found")
            candidate = args.run / "gate_evidence.json"
            evidence = candidate if candidate.is_file() else None
        result = decide(args.gates, evidence, trusted_signers=args.trusted_signers)
        statuses = {"pass": "passed", "fail": "failed", "undetermined": "inconclusive"}
        for gate in result["gates"]:
            gate["status"] = statuses.get(gate["status"], gate["status"])
        return result

    runs = []
    for child in sorted(args.runs.iterdir()):
        manifest = child / "run.json"
        if not manifest.is_file():
            continue
        metadata, _ = read_json(manifest)
        record = {"run_id": metadata.get("run_id", child.name), "manifest": str(manifest),
                  "status": metadata.get("status", "inconclusive"), "evidence": {}}
        for name in ("metrics.json", "failures.jsonl", "gate_decision.json", "report.md"):
            evidence = child / name
            record["evidence"][name] = str(evidence) if evidence.is_file() else None
        runs.append(record)
    result = {"runs": runs, "release_claim": None}
    if args.out:
        args.out.mkdir()
        (args.out / "report.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result
