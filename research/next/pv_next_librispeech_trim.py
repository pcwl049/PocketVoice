"""Bound the effect of the existing forced-split padding option on long D-dev speech."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import sherpa_onnx

from pv_next_eval import edits, normalize, require
from pv_next_librispeech_capacity import BOOTSTRAP, QWEN_FILES, QWEN_PROFILE, recognizer
from pv_next_librispeech_long import MANIFEST, VAD_FILES, generate_windows
from pv_next_resampler_speech import decode, digest, local_speech
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap
from pv_next_vad_capacity_probe import read_plan


def covered(spans):
    covered_ranges = []
    for start, end in sorted(spans):
        if covered_ranges and start <= covered_ranges[-1][1]:
            left, right = covered_ranges[-1]
            covered_ranges[-1] = (left, max(end, right))
        else:
            covered_ranges.append((start, end))
    return covered_ranges


def stage(speech, prior_dir, qwen, planner, vad, out):
    require(digest(speech / "manifest.jsonl") == MANIFEST, "Frozen development audio manifest changed")
    for folder, expected in ((qwen, QWEN_FILES), (vad, VAD_FILES)):
        require(all(digest(folder / leaf) == target for leaf, target in expected.items()), "Model bytes changed")
    previous = json.loads((prior_dir / "report.json").read_bytes())
    old_plan = previous["plan"]
    require(old_plan["manifest_sha256"] == MANIFEST and old_plan["qwen"] == QWEN_PROFILE
            and old_plan["qwen_files_sha256"] == QWEN_FILES and old_plan["vad_files_sha256"] == VAD_FILES
            and old_plan["sherpa_onnx_version"] == sherpa_onnx.__version__ and 512 in old_plan["total_budgets"],
            "Original FireRed scores do not match this run's input or model settings")
    source = list(local_speech(speech, "english", "WER"))
    old = previous["observations"]
    require(len(source) == len(old) == 16, "Expected the same sixteen development clips")
    for (uid, _, _, reader, _, pcm), row in zip(source, old, strict=True):
        require((uid, reader, sha256(pcm).hexdigest()) == (row["id"], row["reader"], row["pcm_sha256"]),
                "Original FireRed score belongs to a different or reordered clip")

    out.mkdir()
    baseline, trimmed = out / "baseline", out / "trimmed"
    baseline.mkdir()
    trimmed.mkdir()
    original = list(generate_windows(planner, vad, source, baseline))
    require(digest(baseline / "firered-plan.txt") == digest(prior_dir / "firered-plan.txt"),
            "New planner with trim disabled differs from the original FireRed plan")
    revised = list(generate_windows(planner, vad, source, trimmed, trim_forced_split=True))
    old_coverage, _, old_chunks = read_plan(baseline / "firered-plan.txt", source, 160000)
    new_coverage, _, new_chunks = read_plan(trimmed / "firered-plan.txt", source, 160000)
    require(old_coverage == new_coverage, "Forced-split padding changed raw input coverage")
    unchanged = []
    rows = []
    for index, (item, orig, modified, prior) in enumerate(zip(source, original, revised, old, strict=True)):
        old_windows, base_audio = orig
        new_windows, trim_audio = modified
        require([row[:2] for row in old_windows] == [row[:2] for row in new_windows],
                "Forced-split padding changed raw FireRed window boundaries")
        old_ranges = covered((start, start + length) for _, parts in old_chunks[index, 0]
                             for start, length in parts if start != -1)
        new_ranges = covered((start, start + length) for _, parts in new_chunks[index, 0]
                             for start, length in parts if start != -1)
        require(old_ranges == new_ranges, "Forced-split padding changed the selected source union")
        previous_requests = [dict(samples=len(pcm) // 2, pcm_sha256=sha256(pcm).hexdigest()) for pcm in base_audio]
        require(previous_requests == prior["firered_requests"], "Original request bytes changed")
        changed = base_audio != trim_audio
        if not changed:
            unchanged.append(index)
        rows.append(dict(id=item[0], reader=item[3], reference_words=prior["reference_words"], changed=changed,
                         baseline_requests=len(base_audio), trimmed_requests=len(trim_audio),
                         samples_removed=sum(map(len, base_audio)) // 2 - sum(map(len, trim_audio)) // 2,
                         baseline=prior["scores"]["firered"]["512"]))
    settings = dict(scope="English D-dev source-time probe of the existing trim option; Qwen CPU with 512 total tokens",
                    prior_report_sha256=digest(prior_dir / "report.json"), planner_sha256=digest(planner),
                    baseline_plan_sha256=digest(baseline / "firered-plan.txt"),
                    trimmed_plan_sha256=digest(trimmed / "firered-plan.txt"), manifest_sha256=MANIFEST,
                    changed_clips=sum(row["changed"] for row in rows), budget=512, qwen_files_sha256=QWEN_FILES,
                    reuse_control_clip=rows[unchanged[0]]["id"] if unchanged else None)
    (out / "preregistered.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    model = recognizer("qwen512", None, qwen)
    for index, (item, (_, trim_audio), row) in enumerate(zip(source, revised, rows, strict=True)):
        if not row["changed"] and index != unchanged[0]:
            row["trimmed"] = row["baseline"]
            continue
        text = " ".join(decode(model, np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768)
                        for pcm in trim_audio).strip()
        scored = dict(word_edits=sum(edits(normalize(item[-2], "WER"), normalize(text, "WER"))),
                      text_sha256=sha256(text.encode("utf-8")).hexdigest(), nonempty=bool(text))
        if not row["changed"]:
            require(all(row["baseline"][key] == value for key, value in scored.items()),
                    "Unchanged request control did not reproduce the original score")
        row["trimmed"] = scored
        print(f"Decoded {row['id']} ({index + 1}/16)", flush=True)
    paired = paired_cluster_bootstrap([
        ClusterTotals(row["reader"], row["baseline"]["word_edits"], row["reference_words"],
                      row["trimmed"]["word_edits"], row["reference_words"]) for row in rows
    ], **BOOTSTRAP)
    summary = dict(samples_removed=sum(row["samples_removed"] for row in rows), baseline_wer=paired.baseline_rate,
                   trimmed_wer=paired.candidate_rate, delta_pp=paired.point_difference_pp,
                   interval_pp=[paired.ci_low_pp, paired.ci_high_pp])
    (out / "report.json").write_text(json.dumps(dict(settings=settings, summary=summary, rows=rows), indent=2) + "\n",
                                     encoding="utf-8")
    print(json.dumps(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("speech", "prior", "qwen", "planner", "vad", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    stage(args.speech, args.prior, args.qwen, args.planner, args.vad, args.out)


if __name__ == "__main__":
    main()
