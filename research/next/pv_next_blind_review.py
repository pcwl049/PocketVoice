"""Prepare and reconcile a local, blinded G03 development rehearsal.

The private key stays with the operator. Only reviewer folders are presented to
reviewers. Inputs must already be authorized for this purpose. This command
produces development evidence and cannot certify a release gate.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from random import Random
import shutil

from pv_next_eval import duplicate_keys, invalid_constant, load_jsonl
from pv_next_stats import bounded_cluster_ratio_interval


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def indexed(rows, field):
    result = {}
    for row in rows:
        key = row[field]
        if not isinstance(key, str) or not key.strip() or key in result:
            raise ValueError(f"Invalid or duplicate {field}: {key!r}")
        result[key] = row
    return result


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(args):
    manifest = args.manifest.resolve()
    rows = indexed(load_jsonl(manifest), "utterance_id")
    arms = [indexed(load_jsonl(path), "utterance_id") for path in (args.first, args.second)]
    if not rows or any(set(rows) != set(arm) for arm in arms):
        raise ValueError("Require one prediction per development utterance in each arm")
    sources = []
    for key, row in rows.items():
        if row["split"] != "development" or row["research_role"] != "D-dev":
            raise ValueError("Only D-dev rehearsal inputs are supported")
        source = (manifest.parent / row["audio_path"]).resolve()
        if not source.is_relative_to(manifest.parent) or source.suffix.lower() not in {".wav", ".flac"}:
            raise ValueError(f"Unsupported local audio path for {key}")
        if digest(source) != row["audio_sha256"]:
            raise ValueError(f"Audio identity mismatch for {key}")
        for arm in arms:
            prediction = arm[key]
            if prediction["audio_sha256"] != row["audio_sha256"] or not isinstance(prediction["raw_text"], str):
                raise ValueError(f"Prediction identity or text mismatch for {key}")
        sources.append((key, source))

    args.out.mkdir()
    review_dirs = [args.out / name for name in ("review_a", "review_b")]
    for target in review_dirs:
        (target / "audio").mkdir(parents=True)
    random = Random(args.seed)
    random.shuffle(sources)
    prediction_hashes = [digest(path) for path in (args.first, args.second)]
    manifest_hash = digest(manifest)
    batch = hashlib.sha256(":".join([manifest_hash, *prediction_hashes, str(args.seed)]).encode()).hexdigest()[:16]
    public, private, audio_hashes = [], {}, {}
    for number, (key, source) in enumerate(sources, 1):
        audio = f"audio/{number:04d}{source.suffix.lower()}"
        audio_hashes[audio] = rows[key]["audio_sha256"]
        for target in review_dirs:
            shutil.copyfile(source, target / audio)
        order = [0, 1]
        random.shuffle(order)
        for position, arm in enumerate(order):
            item = f"{batch}-{number:04d}-{position + 1}"
            public.append(dict(item_id=item, audio=audio, text=arms[arm][key]["raw_text"]))
            private[item] = dict(utterance_id=key, arm=arm, cluster=rows[key]["split_group_id"])

    for target in review_dirs:
        random.shuffle(public)
        dump(target / "items.json", public)
        dump(target / "ratings-template.json", [dict(item_id=row["item_id"], usable=None) for row in public])
        (target / "说明.md").write_text(
            "# 可直接使用盲评\n\n独立试听每条录音，然后阅读该条文字。"
            "如果保留了原意和关键信息，可以直接作为聊天消息发送，请填写 true。"
            "如果漏掉内容、改变原意或需要修正才能发送，请填写 false。"
            "不影响理解的标点差异可以接受。空白表示尚未评分。"
            "请评完自己的文件后交给评审操作员。\n",
            encoding="utf-8",
        )
    key = dict(scope="D-dev_rehearsal", seed=args.seed, manifest_sha256=manifest_hash,
               predictions_sha256=prediction_hashes, audio_sha256=audio_hashes,
               prompts_sha256={target.name: digest(target / "items.json") for target in review_dirs},
               utterances=len(rows), audio_seconds=sum(row["duration_ms"] for row in rows.values()) / 1000,
               items=private)
    dump(args.out / "operator-key.json", key)


def ratings(path, expected):
    rows = indexed(json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=duplicate_keys,
                              parse_constant=invalid_constant), "item_id")
    if set(rows) != expected:
        raise ValueError("Ratings must cover exactly the assigned items")
    result = {item: row["usable"] for item, row in rows.items()}
    if any(type(value) is not bool and value is not None for value in result.values()):
        raise ValueError("Each rating must be true, false or null")
    return result


def score(args):
    key = json.loads((args.packet / "operator-key.json").read_text(encoding="utf-8"))
    audio_hashes = key.get("audio_sha256", {})
    for reviewer, expected in key["prompts_sha256"].items():
        folder = args.packet / reviewer
        if digest(folder / "items.json") != expected:
            raise ValueError("Blind prompts differ from the prepared packet")
        for audio, expected_audio in audio_hashes.items():
            if digest(folder / audio) != expected_audio:
                raise ValueError("Blind audio differs from the prepared packet")
    items = key["items"]
    if args.first.resolve() == args.second.resolve():
        raise ValueError("Use separately completed review files")
    first, second = (ratings(path, set(items)) for path in (args.first, args.second))
    missing = {item for item in items if first[item] is None or second[item] is None}
    disagreements = {item for item in items if item not in missing and first[item] != second[item]}
    scored = {item: first[item] for item in items if item not in missing and item not in disagreements}
    third = {}
    if args.arbiter:
        if missing:
            raise ValueError("Both initial reviews must finish before adjudication")
        third = ratings(args.arbiter, disagreements)
        scored.update({item: value for item, value in third.items() if value is not None})
    remaining = disagreements - scored.keys()
    args.out.mkdir()
    if remaining and not missing:
        public = json.loads((args.packet / "review_a/items.json").read_text(encoding="utf-8"))
        arbiter = [item for item in public if item["item_id"] in disagreements]
        folder = args.out / "arbiter"
        (folder / "audio").mkdir(parents=True)
        for audio in {item["audio"] for item in arbiter}:
            shutil.copyfile(args.packet / "review_a" / audio, folder / audio)
        shutil.copyfile(args.packet / "review_a/说明.md", folder / "说明.md")
        dump(folder / "items.json", arbiter)
        dump(folder / "ratings-template.json", [
            dict(item_id=item["item_id"], usable=third.get(item["item_id"])) for item in arbiter
        ])
    result = dict(scope="D-dev_rehearsal", release_gate="inconclusive", packet_audio_bound=bool(audio_hashes),
                  items=len(items), missing_initial=len(missing), disagreements=len(disagreements),
                  missing_arbitration=len(remaining), complete=len(scored) == len(items))
    if result["complete"]:
        totals = Counter(items[item]["arm"] for item in scored)
        passes = Counter(items[item]["arm"] for item, usable in scored.items() if usable)
        result["arm_rates"] = {arm: dict(usable=passes[arm], total=count, rate=passes[arm] / count)
                               for arm, count in sorted(totals.items())}
    dump(args.out / "result.json", result)
    print(json.dumps(result))


def bounds(args):
    policy = json.loads(args.gates.read_text(encoding="utf-8-sig"))
    gate, = (entry for entry in policy["gates"] if entry["id"] == "G03")
    confidence = policy["comparison"]["confidence_level"]
    if type(confidence) not in {int, float} or not 0 < confidence < 1:
        raise ValueError("Invalid confidence level")
    # Bonferroni allocation gives simultaneous two-sided intervals for both strata.
    tail = (1 - confidence) / 4
    groups = json.loads(args.counts.read_text(encoding="utf-8-sig"))
    if not isinstance(groups, dict) or set(groups) != {"normal", "difficult"}:
        raise ValueError("Require the two preregistered strata")
    results = {}
    for stratum, threshold in (("normal", gate["normal_core_min_fraction"]),
                               ("difficult", gate["preregistered_difficult_min_fraction"])):
        if type(threshold) not in {int, float} or not 0 < threshold < 1:
            raise ValueError(f"Invalid threshold for {stratum}")
        source_rows = groups[stratum]
        if not isinstance(source_rows, list) or any(not isinstance(row, dict) for row in source_rows):
            raise ValueError(f"Expected cluster records for {stratum}")
        unique = indexed(source_rows, "cluster_id")
        rows = [(row["usable"], row["unresolved"], row["total"]) for row in unique.values()]
        low, high = bounded_cluster_ratio_interval(rows, tail_probability=tail)
        usable, unresolved, total = map(sum, zip(*rows))
        results[stratum] = dict(clusters=len(rows), usable=usable, unresolved=unresolved, total=total,
                                observed_usable_fraction_range=[usable / total, (usable + unresolved) / total],
                                interval=[low, high], threshold=threshold,
                                numerical_lower_bound_meets_threshold=low >= threshold)
    print(json.dumps(dict(scope="G03 aggregate interval calculation", release_gate="inconclusive",
                          method="bounded independent cluster Chernoff interval", confidence=confidence,
                          strata=results), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("prepare", prepare), ("score", score)):
        cmd = commands.add_parser(name)
        for field in ("first", "second", "out"):
            cmd.add_argument(f"--{field}", required=True, type=Path)
        cmd.set_defaults(handler=handler)
        if name == "prepare":
            cmd.add_argument("--manifest", required=True, type=Path)
            cmd.add_argument("--seed", required=True, type=int)
        else:
            cmd.add_argument("--packet", required=True, type=Path)
            cmd.add_argument("--arbiter", type=Path)
    interval = commands.add_parser("bounds")
    interval.add_argument("--counts", required=True, type=Path)
    interval.add_argument("--gates", type=Path, default=Path(__file__).parent / "configs/gates.json")
    interval.set_defaults(handler=bounds)
    args = parser.parse_args()
    try:
        args.handler(args)
    except (ValueError, KeyError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
