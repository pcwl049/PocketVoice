"""Measure development-only risk coverage and two-output oracle WER."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from pv_next_eval import require
from pv_next_itn_speech import DEVELOPMENT_MANIFESTS
from pv_next_resampler_speech import digest, local_speech


COVERAGE_PERCENT = (25, 50, 75, 90, 100)
FEATURES = ("long_duration", "low_rms", "clipped_sample_fraction", "output_disagreement")
SEED = "20261205"


def curve(rows, scores):
    order = sorted(range(len(rows)), key=lambda i: (scores[i], rows[i]["tie_rank"]))
    measurements = []
    for percentage in COVERAGE_PERCENT:
        count = (len(rows) * percentage + 99) // 100
        kept = [rows[i] for i in order[:count]]
        errors = sum(row["sensevoice_errors"] for row in kept)
        words = sum(row["words"] for row in kept)
        measurements.append(dict(target_coverage_pct=percentage, kept=count, words=words,
                                 word_edits=errors, wer=errors / words))
    return measurements


def build(speech, capacity_report, pilot):
    manifest = digest(speech / "manifest.jsonl")
    require(manifest == DEVELOPMENT_MANIFESTS["librispeech"], "Unexpected D-dev LibriSpeech membership")
    original = json.loads(capacity_report.read_bytes())
    plan = original["plan"]
    require(plan["manifest_sha256"] == manifest and plan["windows_pilot_selection_sha256"] == digest(pilot),
            "Capacity outputs belong to different speech or pilot inputs")
    outputs = {row["id"]: row for row in original["observations"]}
    require(len(outputs) == len(original["observations"]) == 100, "Missing paired development outputs")
    earlier = {"librispeech:reader:" + x for x in json.loads(pilot.read_bytes())["readers"]}
    rows = []
    for uid, _, _, reader, _, pcm in local_speech(speech, "english", "WER"):
        output = outputs.pop(uid)
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64) / 32768
        require(output["reader"] == reader and output["samples"] == len(samples)
                and output["pcm_sha256"] == sha256(pcm).hexdigest() and output["reference_words"] > 0,
                "Stored development output does not match decoded PCM")
        rms = np.sqrt(np.mean(samples ** 2))
        base, alternate = (output["arms"][key] for key in ("sensevoice", "qwen512"))
        features = [np.log(len(samples) / 16000), -np.log(max(rms, 1e-8)),
                    np.mean(np.abs(samples) >= 0.98),
                    float(base["text_sha256"] != alternate["text_sha256"])]
        rows.append(dict(id=uid, reader=reader,
                         tie_rank=sha256(f"{SEED}/{uid}".encode()).hexdigest(),
                         words=output["reference_words"], sensevoice_errors=base["word_edits"],
                         qwen_errors=alternate["word_edits"], features=list(map(float, features))))
    require(not outputs, "Some recorded outputs were not attached to a source clip")
    readers = {row["reader"] for row in rows}
    remainder = sorted(readers - earlier, key=lambda reader: sha256(f"{SEED}/{reader}".encode()).hexdigest())
    require(len(readers) == 40 and len(earlier) == 10 and len(remainder) == 30, "Unexpected reader partition")
    training = earlier | set(remainder[:10])
    train = [row for row in rows if row["reader"] in training]
    evaluation = [row for row in rows if row["reader"] not in training]
    fitted = np.asarray([row["features"] for row in train])
    held = np.asarray([row["features"] for row in evaluation])
    mean, scale = fitted.mean(axis=0), fitted.std(axis=0)
    scale[scale < 1e-12] = 1.0
    x = (fitted - mean) / scale
    y = np.asarray([row["sensevoice_errors"] / row["words"] for row in train])
    # Fixed ridge penalty, fitted only on the training readers.
    weights = np.linalg.solve(x.T @ x + np.eye(len(FEATURES)), x.T @ (y - y.mean()))
    predicted = (held - mean) / scale @ weights + y.mean()
    curves = {name: curve(evaluation, held[:, i]) for i, name in enumerate(FEATURES)}
    curves["linear_combination"] = curve(evaluation, predicted)
    curves["untuned_hash_order"] = curve(evaluation, np.zeros(len(evaluation)))
    oracle_errors = sum(min(row["sensevoice_errors"], row["qwen_errors"]) for row in evaluation)
    words = sum(row["words"] for row in evaluation)
    return dict(scope="D-dev reader-split risk probe, archived SenseVoice and Qwen CPU correct-boundary outputs",
                capacity_report_sha256=digest(capacity_report), manifest_sha256=manifest,
                train_readers=sorted(training), evaluation_readers=sorted(set(remainder[10:])),
                training_clips=len(train), evaluation_clips=len(evaluation), features=FEATURES,
                combination_coefficients=weights.tolist(), curves=curves,
                oracle=dict(reference_words=words, min_word_edits=oracle_errors, oracle_wer=oracle_errors / words,
                            exact_in_either=sum(min(row["sensevoice_errors"], row["qwen_errors"]) == 0
                                                for row in evaluation)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("speech", "capacity-report", "pilot", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    report = build(args.speech, args.capacity_report, args.pilot)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
