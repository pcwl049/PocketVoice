"""Score the AudioBuffer capacity A/B after common production FireRed windows."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from pv_next_eval import require
from pv_next_native_capacity_probe import CAP, summarize_group
from pv_next_native_context_parity import COHORT, file_sha, observe


def read_plan(plan_path, originals, capacity):
    coverage = {}
    windows = defaultdict(list)
    chunks = defaultdict(list)
    for line in plan_path.read_text(encoding="ascii").splitlines():
        kind, index, *rest = line.split()
        index = int(index)
        require(0 <= index < len(originals), "Unknown VAD utterance index")
        values = list(map(int, rest))
        if kind == "coverage":
            require(index not in coverage and len(values) == 2, "Invalid FireRed coverage record")
            coverage[index] = values
        elif kind == "window":
            require(len(values) == 4, "Invalid FireRed source window")
            windows[index].append(values)
        else:
            require(kind == "chunk" and len(values) >= 4 and len(values) % 2 == 0 and values[0] in (0, capacity),
                    "Invalid AudioBuffer source span")
            cap, batch, *spans = values
            parts = list(zip(spans[::2], spans[1::2], strict=True))
            chunks[index, cap].append((batch, parts))
    require(len(coverage) == len(originals), "Some utterances lack FireRed coverage")
    return coverage, windows, chunks


def build_chunks(audio, source_chunks, cap):
    result = []
    last_batch = -1
    for batch, spans in source_chunks:
        require(batch >= last_batch, "AudioBuffer batches are out of order")
        parts = []
        for start, count in spans:
            require(count > 0 and (start == -1 or 0 <= start < start + count <= len(audio) // 2),
                    "Invalid source or inserted gap bounds")
            parts.append(bytes(count * 2) if start == -1 else audio[2 * start:2 * (start + count)])
        pcm = b"".join(parts)
        require(not cap or len(pcm) <= cap * 2, "A capped AudioBuffer chunk exceeds its limit")
        result.append(pcm)
        last_batch = batch
    return result


def prepare(packet_path, pcm_path, plan_path, out, capacity=CAP):
    packet = json.loads(packet_path.read_bytes())
    originals = packet["clips"]
    require(packet["sample_rate"] == 16000 and file_sha(pcm_path) == packet["pcm_sha256"] and
            Counter(row["language"] for row in originals) == COHORT, "Frozen development input changed")
    coverage, windows, chunks = read_plan(plan_path, originals, capacity)
    out.mkdir()
    rows, position, previous = [], 0, 0
    source_rows = []
    with pcm_path.open("rb") as input_stream, (out / "development.pcm").open("xb") as target:
        for index, row in enumerate(originals):
            count = row["end"] - previous
            audio = input_stream.read(2 * count)
            require(len(audio) == 2 * count and coverage[index] == [count, count - 320 - count % 160],
                    "Incomplete FireRed PCM coverage")
            last = union = 0
            for begin, end, padded_start, padded_end in windows[index]:
                require(0 <= padded_start <= begin < end <= padded_end <= count and end >= last,
                        "Invalid or unordered FireRed source window")
                union += end - max(begin, last)
                last = end
            data = {cap: build_chunks(audio, chunks[index, cap], cap) for cap in (0, capacity)}
            require(bool(windows[index]) == bool(data[0]) and b"".join(data[0]) == b"".join(data[capacity]),
                    "Original and capped decoded input differ beyond request boundaries")
            source_rows.append(dict(id=row["id"], language=row["language"], metric=row["metric"], speaker=row["speaker"],
                                    reference=row["reference"], raw_window_samples=union, samples=count,
                    windows=len(windows[index]), requests=[len(data[0]), len(data[capacity])]))
            for cap in ((0, capacity) if index % 2 == 0 else (capacity, 0)):
                for chunk in data[cap]:
                    position += len(chunk) // 2
                    target.write(chunk)
                    rows.append(dict(id=row["id"], cap=cap, end=position))
            previous = row["end"]
    require(position > 0, "FireRed did not emit any requests")
    (out / "window-ends.txt").write_text(f"{position}\n" + "".join(f"{row['end']}\n" for row in rows), encoding="ascii")
    (out / "packet.json").write_text(
        json.dumps(dict(sample_rate=16000, total_samples=position, capacity=capacity,
                        pcm_sha256=file_sha(out / "development.pcm"),
                        source_packet_sha256=file_sha(packet_path), vad_plan_sha256=file_sha(plan_path),
                        originals=source_rows, clips=rows), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def compare(packet_path, terminal_log, out):
    packet = json.loads(packet_path.read_bytes())
    capacity = packet.get("capacity", CAP)
    require(capacity in (CAP, 160000), "Unexpected capacity arm")
    clips = packet["clips"]
    originals = {row["id"]: row for row in packet["originals"]}
    require(Counter(row["language"] for row in originals.values()) == COHORT, "Unexpected development cohort")
    init, observations = observe(terminal_log, clips)
    requests = defaultdict(list)
    for row, observation in zip(clips, observations, strict=True):
        requests[row["id"], row["cap"]].append(observation)
    languages = {}
    for language in COHORT:
        ids = [uid for uid, row in originals.items() if row["language"] == language]
        subset = [originals[uid] for uid in ids]
        language_report = summarize_group(ids, originals, requests, capacity)
        language_report["vad_no_windows"] = sum(not row["windows"] for row in subset)
        language_report["source_samples_in_raw_windows"] = sum(row["raw_window_samples"] for row in subset)
        language_report["source_samples"] = sum(row["samples"] for row in subset)
        languages[language] = language_report
    report = dict(scope="D-dev production FireRed and source-time merge plan; no live transport or release claim",
                  packet_sha256=file_sha(packet_path), init_us=init, utterances=len(originals), capacity=capacity,
                  requests=len(clips), languages=languages)
    with out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--pcm", type=Path, required=True)
    prep.add_argument("--plan", type=Path, required=True)
    prep.add_argument("--capacity", type=int, choices=(CAP, 160000), default=CAP)
    evaluate = sub.add_parser("compare")
    evaluate.add_argument("--terminal-log", type=Path, required=True)
    for command in (prep, evaluate):
        command.add_argument("--packet", type=Path, required=True)
        command.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.packet, args.pcm, args.plan, args.out, args.capacity)
    else:
        compare(args.packet, args.terminal_log, args.out)


if __name__ == "__main__":
    main()
