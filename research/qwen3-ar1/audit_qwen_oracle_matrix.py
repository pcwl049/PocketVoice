"""Reconstruct the 12 Qwen oracle cells with like-for-like stage labels."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import wave

from audit_strict_verifier import EOS_IDS


VOCABULARY_SIZE = 151936


def groups(path):
    rows = {}
    active = None
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, *fields = line.strip().split(",")
        if key == "wav":
            active = defaultdict(list)
            if fields[0] in rows:
                raise ValueError(f"Duplicate WAV in {path}")
            rows[fields[0]] = active
        elif active is not None:
            active[key].append(fields)
    return rows


def take_row(wav, data, path, width, slots, seconds, older):
    windows = data["oracle_round"]
    expected = [tuple(map(int, x[:2])) for x in data["token"]]
    compared = [tuple(map(int, x)) for x in data["oracle_token"]]
    if not expected or not windows or [row[:2] for row in compared] != expected[1:]:
        raise ValueError(f"{path}/{wav}: oracle not aligned to native AR1")
    (stop,), = data["stop"]
    tokens = [token for _, token in expected]
    prompt_rows = data.get("prompt_rows", [])
    prompt = None
    if prompt_rows:
        (value,), = prompt_rows
        prompt = int(value)
    if (expected != list(enumerate(tokens)) or not len(tokens) <= slots
            or (prompt is not None and not 0 < prompt <= slots - len(tokens))
            or any(not 0 <= token < VOCABULARY_SIZE for token in tokens)
            or any(not 0 <= row[2] < VOCABULARY_SIZE for row in compared)):
        raise ValueError(f"{path}/{wav}: invalid token positions, vocabulary or context budget")
    if (stop != "eos" or tokens[-1] not in EOS_IDS or EOS_IDS.intersection(tokens[:-1])
            or data.get("limit_reason")):
        raise ValueError(f"{path}/{wav}: invalid native EOS trace in the natural-stop matrix")
    position = 1
    prefix = 0
    late_name = "decoder_and_head_wall_ms" if older else "rerank_ms"
    totals = dict(snapshot_ms=0., decoder_graph_ms=0., head_ms=0., **{late_name: 0.}, verifier_ms=0.)
    mismatches = []
    for start, count, accepted, *times in windows:
        start, count, accepted = map(int, (start, count, accepted))
        if start != position or not 0 < count <= width or not 0 <= accepted <= count:
            raise ValueError(f"{path}/{wav}: bad window")
        actual = compared[start-1:start-1+count]
        if len(actual) != count:
            raise ValueError(f"{path}/{wav}: short token window")
        matched_prefix = next((i for i, (_, before, after) in enumerate(actual) if before != after), count)
        if matched_prefix != accepted:
            raise ValueError(f"{path}/{wav}: prefix count contradicts log")
        mismatches.extend([row for row in actual if row[1] != row[2]])
        prefix += accepted
        position += count
        values = [float(x) for x in times]
        if len(values) != len(totals) or not all(math.isfinite(v) and v >= 0 for v in values):
            raise ValueError(f"{path}/{wav}: invalid stage times")
        for name, value in zip(totals, values, strict=True):
            totals[name] += value
    compared_count, exact_count, accepted_count = position-1, position-1-len(mismatches), prefix
    summary = data["oracle_summary"]
    if (not older or summary) and summary != [[str(compared_count), str(exact_count), str(accepted_count)]]:
        raise ValueError(f"{path}/{wav}: oracle summary contradicts individual windows")
    if len(expected) != position:
        raise ValueError(f"{path}/{wav}: final native token missing")
    blocks = [tuple(map(int, x)) for x in data["rollback"]]
    return dict(wav=wav, source=path.name, seconds=seconds, stop=stop, prompt_rows=prompt, windows=len(windows),
                compared=compared_count, exact=exact_count, accepted=prefix, mismatches=mismatches,
                premature_eos=sum(before not in EOS_IDS and after in EOS_IDS for _, before, after in mismatches),
                wrong_eos_id=sum(before in EOS_IDS and after in EOS_IDS for _, before, after in mismatches),
                missing_eos=sum(before in EOS_IDS and after not in EOS_IDS for _, before, after in mismatches),
                injection_cases=len(blocks), injection_passed=sum(bool(row[-1] and row[-2]) for row in blocks), **totals)


def aggregate(rows):
    fields = ("windows", "compared", "exact", "accepted", "premature_eos", "wrong_eos_id", "missing_eos",
              "injection_cases", "injection_passed", "snapshot_ms",
              "decoder_graph_ms", "head_ms", "decoder_and_head_wall_ms", "rerank_ms", "verifier_ms")
    result = {"requests": len(rows), "requests_with_prompt_rows": sum(row["prompt_rows"] is not None for row in rows)}
    for field in fields:
        result[field] = sum(r[field] for r in rows) if rows and all(field in r for r in rows) else None
    result["ms_per_candidate"] = result["verifier_ms"] / result["compared"] if result["compared"] else None
    result["ms_per_accepted_prefix"] = result["verifier_ms"] / result["accepted"] if result["accepted"] else None
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("ar4_256", type=Path, help="directory with the 1.7B/256 AR4 oracle-*.log")
    parser.add_argument("output", type=Path)
    parser.add_argument("--wav-dir", type=Path, action="append", default=[], help="actual unmodified WAV folders")
    parser.add_argument("--short-06-256", type=Path, help="additional short onyx replays, separate from old runs")
    parser.add_argument("--alias", action="append", default=[], metavar="WAV=PATH",
                        help="use a separately verified equivalent WAV when archives renamed it")
    args = parser.parse_args()
    aliases = {}
    for alias in args.alias:
        name, separator, filename = alias.partition("=")
        if not separator or name in aliases or Path(name).name != name or not filename:
            parser.error("expected a unique archive WAV name and matching file path")
        aliases[name] = Path(filename)
    durations = {}

    def duration(wav):
        if wav not in durations:
            paths = [aliases[wav]] if wav in aliases else [directory / wav for directory in args.wav_dir]
            lengths = set()
            for path in paths:
                if path.is_file():
                    with wave.open(str(path), "rb") as audio:
                        lengths.add(audio.getnframes() / audio.getframerate())
            if len(lengths) > 1:
                raise ValueError(f"Conflicting archived WAV duration: {wav}")
            durations[wav] = next(iter(lengths), None)
        return durations[wav]

    base = args.archive
    f = base / "followup-20261201-123202"
    report = {}
    for model, slots, width, directory, pattern, clips in [
        *(("06",128,w,base/f"ar{w}-verifier","batch-*.log",90) for w in (2,4,8)),
        ("06",256,2,f/"qwen06-256-oracle-ar2-retry/ar2","validation-*.wav.log",4),
        *(("06",256,w,f/f"qwen06-256-oracle/ar{w}","validation-*.wav.log",4) for w in (4,8)),
        ("17",128,2,f/"qwen17-ar2-slots128-native-tail-20261201-213921","*.wav.log",3),
        ("17",128,4,f/"qwen17-ar4-slots128-native-tail-20261201-215540","*.wav.log",3),
        ("17",128,8,f/"qwen17-ar8-oracle","*.wav.log",2),
        ("17",256,2,f/"qwen17-ar2-slots256-native-tail-20261201-223413","*.wav.log",3),
        ("17",256,4,args.ar4_256,"oracle-?.log",6),
        ("17",256,8,f/"qwen17-ar8-slots256-native-tail-20261201-220827","*.wav.log",3),
    ]:
        rows = [take_row(wav, fields, path, width, slots, duration(wav), model == "06" and slots == 128)
                for path in sorted(directory.glob(pattern))
                for wav, fields in groups(path).items()]
        if (len(rows) != clips or len({row["wav"] for row in rows}) != clips
                or all(row["exact"] == row["compared"] for row in rows)):
            raise ValueError(f"Wrong coverage or missing recorded counterexample: {model}/{slots}/AR{width}")
        short = [row for row in rows if row["seconds"] is not None and row["seconds"] < 4]
        long = [row for row in rows if row["seconds"] is not None and row["seconds"] >= 4]
        unknown = [row for row in rows if row["seconds"] is None]
        report[f"{model}/{slots}/AR{width}"] = dict(all=aggregate(rows), short=aggregate(short), long=aggregate(long),
                                                  unknown_duration=aggregate(unknown), rows=rows)
    if args.short_06_256:
        for width in (2, 4, 8):
            folder = args.short_06_256 / f"ar{width}"
            rows = []
            for path in sorted(folder.glob("*.wav.log")):
                (wav, data), = groups(path).items()
                native = groups(args.short_06_256 / f"{wav}.native.log")[wav]
                if ([row[:2] for row in data["token"]] != [row[:2] for row in native["token"]]
                        or data["stop"] != native["stop"]):
                    raise ValueError(f"{path}: independent native run differs")
                seconds = duration(wav)
                if seconds is None or not 0 < seconds < 4:
                    raise ValueError(f"Unverified short WAV duration: {wav}")
                rows.append(take_row(wav, data, path, width, 256, seconds, False))
            if len(rows) != 2:
                raise ValueError(f"Missing supplemental short cases for AR{width}")
            report[f"06/256/AR{width}"]["supplemental_short"] = dict(all=aggregate(rows), rows=rows)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for cell, info in report.items():
        total = info["all"]
        print(cell, total["requests"], f"{total['exact']}/{total['compared']}", total["ms_per_candidate"],
              f"unknown_duration={info['unknown_duration']['requests']}")


if __name__ == "__main__":
    main()
