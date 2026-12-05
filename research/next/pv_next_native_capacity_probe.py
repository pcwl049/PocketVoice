"""Prepare and score an onyx A/B using the production PC AudioBuffer's split plan."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from pv_next_eval import edits, normalize, require
from pv_next_native_context_parity import COHORT, file_sha, observe
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap


CAP = 128000


def prepare(packet_path, pcm_path, split_plan, out):
    source = json.loads(packet_path.read_bytes())
    clips = source["clips"]
    require(source["sample_rate"] == 16000 and file_sha(pcm_path) == source["pcm_sha256"]
            and Counter(row["language"] for row in clips) == COHORT, "Frozen development PCM changed")
    planned = defaultdict(list)
    for line in split_plan.read_text(encoding="ascii").splitlines():
        index, cap, start, end = map(int, line.split())
        require(0 <= index < len(clips) and cap in {0, CAP}, "Unexpected production split record")
        planned[index, cap].append((start, end))
    require(len(planned) == len(clips) * 2, "Missing capacity arm")
    out.mkdir()
    rows, position, begin = [], 0, 0
    with pcm_path.open("rb") as pcm, (out / "development.pcm").open("xb") as target:
        for index, row in enumerate(clips):
            count = row["end"] - begin
            audio = pcm.read(count * 2)
            require(len(audio) == count * 2 and planned[index, 0] == [(0, count)], "Whole PCM is incomplete")
            # Alternate arm order while keeping the chunks within an arm in source order.
            for cap in ((0, CAP) if index % 2 == 0 else (CAP, 0)):
                previous = 0
                for start, end in planned[index, cap]:
                    require(start == previous and start < end <= count and (not cap or end - start <= cap),
                            "The AudioBuffer plan cuts, overlaps or exceeds the proposed cap")
                    target.write(audio[start * 2:end * 2])
                    position += end - start
                    rows.append(dict(**{key: row[key] for key in ("id", "language", "metric", "speaker", "reference")},
                                     cap=cap, original_samples=count, end=position))
                    previous = end
                require(previous == count, "The AudioBuffer plan dropped an original sample")
            begin = row["end"]
    (out / "window-ends.txt").write_text(f"{position}\n" + "".join(f"{row['end']}\n" for row in rows), encoding="ascii")
    (out / "packet.json").write_text(
        json.dumps(dict(sample_rate=16000, total_samples=position, pcm_sha256=file_sha(out / "development.pcm"),
                        source_packet_sha256=file_sha(packet_path), audio_buffer_plan_sha256=file_sha(split_plan),
                        clips=rows), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def summarize_group(ids, originals, chunks, capacity=CAP):
    by_speaker = defaultdict(Counter)
    candidate = f"cap_{capacity}"
    totals = {"unlimited": Counter(), candidate: Counter()}
    exact_text_matches = 0
    for uid in ids:
        row = originals[uid]
        ref = normalize(row["reference"], row["metric"])
        require(bool(ref), "Missing reference units")
        span_errors = []
        transcripts = []
        for cap, name in ((0, "unlimited"), (capacity, candidate)):
            requests = chunks[uid, cap]
            transcript = " ".join(item["text"] for item in requests if item["text"])
            substitutions, deletions, insertions = edits(ref, normalize(transcript, row["metric"]))
            totals[name].update(substitutions=substitutions, deletions=deletions, insertions=insertions,
                                reference_units=len(ref), requests=len(requests),
                                decode_microseconds=sum(item["decode_us"] for item in requests),
                                failed_requests=sum(not item["ok"] for item in requests),
                                empty_requests=sum(not item["text"] for item in requests))
            transcripts.append(transcript)
            span_errors.append(substitutions + deletions + insertions)
        by_speaker[row["speaker"]].update(base=span_errors[0], cap=span_errors[1], units=len(ref))
        exact_text_matches += transcripts[0] == transcripts[1]
    for arm, counts in totals.items():
        totals[arm] = dict(counts, error_rate=(counts["substitutions"] + counts["deletions"] + counts["insertions"])
                           / counts["reference_units"])
    delta = 100 * (totals[candidate]["error_rate"] - totals["unlimited"]["error_rate"])
    interval = None
    if len(by_speaker) >= 2:
        paired = paired_cluster_bootstrap([ClusterTotals(key, row["base"], row["units"], row["cap"], row["units"])
                                           for key, row in by_speaker.items()], seed=20261204, resamples=2000)
        interval = [paired.ci_low_pp, paired.ci_high_pp]
    return dict(clips=len(ids), exact_text_matches=exact_text_matches, arms=totals, speaker_groups=len(by_speaker),
                delta_pp=delta, exploratory_ci_pp=interval)


def compare(packet_path, terminal_log, out):
    rows = json.loads(packet_path.read_bytes())["clips"]
    init, observations = observe(terminal_log, rows)
    originals = {row["id"]: row for row in rows}
    require(Counter(row["language"] for row in originals.values()) == COHORT, "Unexpected development cohort")
    chunks = defaultdict(list)
    for row, observation in zip(rows, observations, strict=True):
        chunks[row["id"], row["cap"]].append(observation)
    groups = {}
    for language in COHORT:
        ids = [uid for uid, row in originals.items() if row["language"] == language]
        affected = [uid for uid in ids if originals[uid]["original_samples"] > CAP]
        groups[language] = dict(all=summarize_group(ids, originals, chunks),
                                above_cap=summarize_group(affected, originals, chunks) if affected else None)
    report = dict(scope="fixed D-dev utterance boundaries, production AudioBuffer and native QNN; no live VAD",
                  packet_sha256=file_sha(packet_path), compared_clips=len(originals), requests=len(rows),
                  proposed_capacity_samples=CAP, init_us=init, languages=groups)
    with out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    prep = subs.add_parser("prepare")
    prep.add_argument("--pcm", type=Path, required=True)
    prep.add_argument("--split-plan", type=Path, required=True)
    score = subs.add_parser("compare")
    score.add_argument("--terminal-log", type=Path, required=True)
    for sub in (prep, score):
        sub.add_argument("--packet", type=Path, required=True)
        sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.packet, args.pcm, args.split_plan, args.out)
    else:
        compare(args.packet, args.terminal_log, args.out)


if __name__ == "__main__":
    main()
