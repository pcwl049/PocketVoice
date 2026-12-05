"""Measure a controlled eight-second segmentation on long English development inputs."""

import argparse
from collections import Counter
import json
from pathlib import Path

from pv_next_eval import edits, normalize, require
from pv_next_native_context_parity import file_sha, observe


RATE = 16000
LONG = 12 * RATE
MAX_PART = 8 * RATE


def prepare(packet_path, pcm_path, out):
    original = json.loads(packet_path.read_bytes())
    require(file_sha(pcm_path) == original["pcm_sha256"] and original["sample_rate"] == RATE,
            "Frozen context parity input changed")
    probes = []
    position = 0
    previous = 0
    out.mkdir()
    with pcm_path.open("rb") as source, (out / "development.pcm").open("xb") as target:
        for row in original["clips"]:
            count = row["end"] - previous
            if row["language"] == "english" and count >= LONG:
                source.seek(previous * 2)
                pcm = source.read(count * 2)
                require(len(pcm) == count * 2, "Incomplete development PCM")
                target.write(pcm)
                position += count
                probes.append(dict(id=row["id"], arm="whole", end=position, reference=row["reference"]))
                parts = (count + MAX_PART - 1) // MAX_PART
                for index in range(1, parts + 1):
                    a, b = (index - 1) * count // parts, index * count // parts
                    target.write(pcm[a * 2:b * 2])
                    position += b - a
                    probes.append(dict(id=row["id"], arm="segmented", end=position, reference=row["reference"]))
            previous = row["end"]
    require(sum(row["arm"] == "whole" for row in probes) == 14, "Long English diagnostic cohort changed")
    (out / "window-ends.txt").write_text(f"{position}\n" + "".join(f"{row['end']}\n" for row in probes), encoding="ascii")
    report = dict(sample_rate=RATE, total_samples=position, pcm_sha256=file_sha(out / "development.pcm"),
                  original_packet_sha256=file_sha(packet_path), clips=probes)
    (out / "packet.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def compare(packet_path, terminal_log, out):
    clips = json.loads(packet_path.read_bytes())["clips"]
    init, observations = observe(terminal_log, clips)
    texts = {}
    references = {}
    for row, event in zip(clips, observations, strict=True):
        require(event["ok"], "One of the original or segmented inputs did not decode")
        texts.setdefault((row["id"], row["arm"]), []).append(event["text"])
        references[row["id"]] = normalize(row["reference"], "WER")
    counts = {}
    for arm in ("whole", "segmented"):
        totals = Counter()
        for uid, ref in references.items():
            sections = texts[uid, arm]
            require(bool(sections) and (len(sections) == 1 if arm == "whole" else len(sections) > 1),
                    "Missing or duplicated comparison windows")
            hypothesis = normalize(" ".join(sections), "WER")
            sub, delete, insert = edits(ref, hypothesis)
            totals.update(substitutions=sub, deletions=delete, insertions=insert, reference_words=len(ref))
        counts[arm] = dict(totals, wer=(totals["substitutions"] + totals["deletions"] + totals["insertions"])
                           / totals["reference_words"])
    result = dict(scope="exploratory long-English subset after observing a duration-linked deletion pattern",
                  packet_sha256=file_sha(packet_path), compared_clips=len(references),
                  request_count=len(clips), init_us=init, scores=counts)
    with out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    prep = subs.add_parser("prepare")
    prep.add_argument("--pcm", type=Path, required=True)
    score = subs.add_parser("compare")
    score.add_argument("--terminal-log", type=Path, required=True)
    for sub in (prep, score):
        sub.add_argument("--packet", type=Path, required=True)
        sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.packet, args.pcm, args.out)
    else:
        compare(args.packet, args.terminal_log, args.out)


if __name__ == "__main__":
    main()
