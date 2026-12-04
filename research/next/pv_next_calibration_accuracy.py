"""Score the G08 acoustic accuracy route on the bound D-adapt pair."""
from hashlib import sha256

from pv_next_decisions import local_path, receipt_snapshot
from pv_next_eval import clean, edits, normalize, parse_jsonl, reference_text, require
from pv_next_targeted import ACOUSTIC, targeted_measurement


def accuracy_spec(policy, settings, record, root, cohort, targets):
    accuracy = settings["accuracy"]
    require(accuracy["target"] == ACOUSTIC, "This G08 accuracy adapter requires the frozen acoustic target")
    require(cohort["speakers"] >= 30, "D-adapt confirmation requires at least 30 speakers")
    ids = accuracy["utterance_ids"]
    require(isinstance(ids, list) and ids and all(isinstance(uid, str) and uid in targets for uid in ids)
            and len(set(ids)) == len(ids), "G08 accuracy target must be a distinct frozen D-adapt slice")
    conditions = accuracy["acoustic_conditions"]
    require(isinstance(conditions, list) and conditions and all(clean(value) for value in conditions)
            and all(targets[uid]["acoustic_condition"] in conditions for uid in ids),
            "G08 target must match the frozen acoustic conditions")
    gate, = [gate for gate in policy["gates"] if gate["id"] == "G07"]
    target, = [item for item in gate["alternatives"] if item["target"] == ACOUSTIC]
    goal = target["min_point_estimate_relative_error_reduction_fraction"]
    minimum = accuracy["min_baseline_errors"]
    confidence = policy["comparison"]["confidence_level"]
    floor = gate["recommended_min_B0_error_events_per_screening_slice"]
    require(type(goal) in {int, float} and 0 < goal <= 1 and confidence == 0.95
            and type(minimum) is int and minimum > 0 and type(floor) is int and floor > 0,
            "Invalid frozen G08 accuracy threshold or adequacy rule")
    require(type(accuracy["min_clusters"]) is int and accuracy["min_clusters"] >= 2
            and type(accuracy["resamples"]) is int and 100 <= accuracy["resamples"] <= 20_000
            and type(accuracy["seed"]) is int, "Invalid frozen G08 accuracy statistics")
    snapshots = prediction_snapshots(root, record["accuracy"])
    return dict(accuracy=accuracy, goal=goal, minimum=minimum, confidence=confidence,
                floor=floor, snapshots=snapshots)


def prediction_snapshots(root, record):
    snapshots = {arm: receipt_snapshot(root, record[arm]) for arm in ("baseline", "candidate")}
    require(not snapshots["baseline"][0].samefile(snapshots["candidate"][0]),
            "Calibration accuracy arms reused a prediction file")
    return snapshots


def paired_predictions(path, data, observed):
    transcriptions = {}
    for record in parse_jsonl((line.decode("utf-8") for line in data.splitlines()), path.name):
        uid, raw = record["utterance_id"], record["raw_text"]
        require(uid in observed and uid not in transcriptions and isinstance(raw, str),
                "Invalid or duplicate calibration transcript")
        sample = observed[uid]
        require(record["run_id"] == sample["run_id"] and record["audio_sha256"] == sample["audio_sha256"],
                "A transcript belongs to a different run or input")
        if sample["terminal"] == "text":
            require(bool(raw.strip()) and sha256(raw.encode("utf-8")).hexdigest() == sample["raw_text_sha256"],
                    "A transcript differs from the observed terminal text")
        else:
            require(raw == "", "A no-text or failed request gained a transcript")
        transcriptions[uid] = raw
    require(transcriptions.keys() == observed.keys(), "Calibration transcripts dropped a measured request")
    return transcriptions


def mer_totals(root, reference_root, ids, snapshots, targets, metadata, runs):
    references = local_path(root, reference_root)
    require(references.is_dir(), "Calibration reference root is not a directory")
    preds = {arm: paired_predictions(path, data, runs[arm]) for arm, (path, data) in snapshots.items()}
    totals = {}
    for uid in ids:
        ref = normalize(reference_text(references, targets[uid]), "MER")
        require(ref, "Calibration MER needs a nonempty reference")
        counts = totals.setdefault(metadata[uid]["group"], [0, 0, 0])
        counts[0] += sum(edits(ref, normalize(preds["baseline"][uid], "MER")))
        counts[1] += sum(edits(ref, normalize(preds["candidate"][uid], "MER")))
        counts[2] += len(ref)
    return totals


def score_accuracy(spec, root, targets, metadata, runs):
    accuracy = spec["accuracy"]
    totals = mer_totals(root, accuracy["reference_root"], accuracy["utterance_ids"], spec["snapshots"],
                        targets, metadata, runs)
    speakers = len({metadata[uid]["speaker"] for uid in accuracy["utterance_ids"]})
    if len(totals) < accuracy["min_clusters"]:
        return "undetermined", ["insufficient independent target clusters"], dict(n_clusters=len(totals),
                                                                                 target_speakers=speakers)
    decision, missing, measurement = targeted_measurement(
        totals, accuracy, spec["confidence"], spec["goal"], spec["floor"], spec["minimum"])
    measurement["target_speakers"] = speakers
    return decision, missing, measurement
