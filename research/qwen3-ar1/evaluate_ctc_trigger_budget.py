"""Fit one-shot CTC trigger rules and replay their budget on held-out utterances."""
import argparse
import hashlib
from itertools import product
import json
from pathlib import Path
from statistics import median, quantiles

from evaluate_ctc_draft import ASR_TEXT, prefix_length


WIDTHS = (2, 4, 8)
VERIFY_MS = (0, 50, 100, 200)


def read(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def align(drafts, timings):
    names = [row["wav"] for row in timings]
    if len(names) != len(set(names)) or set(names) != drafts.keys():
        raise ValueError("Draft and AR1 segment coverage differ")
    rows = []
    for row in timings:
        draft = drafts[row["wav"]]
        if (row["language"] != draft["language"] or abs(row["audio_seconds"]-draft["duration_s"]) > 0.0001
                or len(row["tokens"]) != len(row["token_ms"])):
            raise ValueError(f"Draft and AR1 metadata differ for {row['wav']}")
        tokens = row["tokens"]
        start = tokens.index(ASR_TEXT)+1 if ASR_TEXT in tokens else len(tokens)
        accepted = prefix_length(draft["proposed"], tokens[start:])
        saved = {width: sum(row["token_ms"][start:start+min(width, accepted)]) for width in WIDTHS}
        rows.append(dict(id=row["id"], duration=draft["duration_s"], offered=len(draft["proposed"]),
                         draft_ms=draft["ctc_ms"]+draft["tokenize_ms"], saved=saved, accepted=accepted,
                         native_ms=row["warm_wall_ms"]))
    return rows


def replay(rows, rule, verifier_ms):
    width, min_seconds, min_draft_tokens = rule
    total_draft = total_attempts = no_match = 0
    latencies = []
    net_ms = 0.0
    for row in rows:
        spent = saved = 0.0
        if width and row["duration"] >= min_seconds:
            spent = row["draft_ms"]
            total_draft += 1
            if row["offered"] >= min_draft_tokens:
                spent += verifier_ms
                saved = row["saved"][width]
                total_attempts += 1
                no_match += row["accepted"] == 0
        net_ms += saved-spent
        latencies.append(row["native_ms"]+spent-saved)
    return net_ms, total_draft, total_attempts, no_match, latencies


def summarize(rows, rule, verifier_ms):
    net, drafted, launched, no_match, latencies = replay(rows, rule, verifier_ms)
    width, seconds, tokens = rule
    return dict(rule=dict(width=width, min_audio_s=seconds, min_draft_tokens=tokens), drafted=drafted,
                launched=launched, no_match=no_match, mean_savings_ms=round(net/len(rows), 3),
                p50_ms=round(median(latencies), 3),
                p95_ms=round(quantiles(latencies, n=100, method="inclusive")[94], 3))


def is_heldout(utterance):
    return hashlib.sha256(utterance.encode("utf-8")).digest()[0] % 5 in (0, 1)


def evaluate(rows, android=()):
    train, holdout = [], []
    for row in rows:
        (holdout if is_heldout(row["id"]) else train).append(row)
    if len(train) < 2 or len(holdout) < 2 or {r["id"] for r in train} & {r["id"] for r in holdout}:
        raise ValueError("Expected disjoint, nonempty train and held-out utterances")
    disabled = (0, 0, 0)
    fixed = [(width, 0, 1) for width in WIDTHS]
    candidates = list(product(WIDTHS, (0, 1, 1.5, 2, 3, 4), (1, 2, 4, 6, 8)))
    runs = {}
    for ms in VERIFY_MS:
        best = max([disabled, *candidates], key=lambda rule: replay(train, rule, ms)[0])
        best_fixed = max([disabled, *fixed], key=lambda rule: replay(train, rule, ms)[0])
        runs[ms] = dict(trigger=summarize(holdout, best, ms), fixed=summarize(holdout, best_fixed, ms))
        if android:
            runs[ms]["archived_android"] = summarize(android, best, ms)
    report = dict(train_segments=len(train), train_utterances=len({r["id"] for r in train}),
                  heldout_segments=len(holdout), heldout_utterances=len({r["id"] for r in holdout}),
                  native=summarize(holdout, disabled, 0), verifier_cost_scenarios_ms=runs)
    if android:
        report["archived_android"] = dict(segments=len(android), native=summarize(android, disabled, 0))
    return report


def load_android(path, drafts):
    rows = {}
    for entry in read(path):
        if entry["kind"] != "segment":
            continue
        name = entry["name"]
        if name in rows:
            raise ValueError(f"Duplicate Android draft {name}")
        rows[name] = dict(drafts[name], proposed=entry["proposed"], duration_s=entry["samples"]/16000,
                          ctc_ms=entry["ctc_ms"], tokenize_ms=entry["encode_ms"]+entry["result_and_trim_ms"])
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("drafts", type=Path)
    parser.add_argument("ar1_06", type=Path)
    parser.add_argument("ar1_17", type=Path)
    parser.add_argument("--android-drafts", type=Path, help="Archived Native SenseVoice segments in JSONL")
    args = parser.parse_args()
    rows = read(args.drafts)
    drafts = {row["name"]: row for row in rows}
    if len(drafts) != len(rows):
        raise ValueError("Duplicate draft segment")
    android = load_android(args.android_drafts, drafts) if args.android_drafts else {}
    report = {}
    for model, path in (("06", args.ar1_06), ("17", args.ar1_17)):
        timings = read(path)
        eligible = [row for row in timings if row["wav"] in android and is_heldout(row["id"])]
        targets = {row["wav"]: android[row["wav"]] for row in eligible}
        report[model] = evaluate(align(drafts, timings), align(targets, eligible))
    print(json.dumps(report, indent=2))
