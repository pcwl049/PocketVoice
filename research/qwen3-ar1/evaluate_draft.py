"""Measure draft proposals against frozen AR1 token tapes, without running HTP verification."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import time

EOS = frozenset((151643, 151645))


def fixed_prefix(history, prefix, width):
    if history:
        return []
    return prefix[:width]


def ngram(history, order, width):
    if len(history) <= order:
        return []
    query = history[-order:]
    for previous in range(len(history) - order - 1, -1, -1):
        if history[previous:previous + order] == query:
            start = previous + order
            return history[start:start + width]
    return []


def compare(tokens, draft, total, eos=EOS):
    pos = 0
    while pos < len(tokens):
        before = time.perf_counter_ns()
        proposal = draft(tokens[:pos])[:len(tokens) - pos]
        total["proposal_ns"] += time.perf_counter_ns() - before
        total["positions"] += 1
        if not proposal:
            pos += 1
            continue
        total["draft_rounds"] += 1
        total["proposed"] += len(proposal)
        accepted = 0
        for candidate, target in zip(proposal, tokens[pos:]):
            if candidate != target:
                break
            accepted += 1
            if target in eos:
                break
        total["matched_prefix_tokens"] += accepted
        total["matching_rounds"] += accepted == len(proposal)
        correction = int(accepted < len(proposal) and not (accepted and tokens[pos + accepted - 1] in eos))
        total["corrections"] += correction
        pos += accepted + correction


def report(rows, prefix, width, orders, eos=EOS):
    strategies = {"prefix": lambda history: fixed_prefix(history, prefix, width)}
    for order in orders:
        strategies[f"ngram-{order}"] = lambda history, order=order: ngram(history, order, width)
    groups = defaultdict(Counter)
    for row in rows:
        for segment in row["segments"]:
            tokens = segment["tokens"]
            if bool(tokens and tokens[-1] in eos) != (segment["stop"] == "eos"):
                raise ValueError(f"Invalid EOS in {row['id']}")
            for name, draft in strategies.items():
                # Measure each tape once, then aggregate that same observation by language.
                sample = Counter(segments=1, target_tokens=len(tokens))
                compare(tokens, draft, sample, eos)
                groups[("all", name)].update(sample)
                groups[(row["language"], name)].update(sample)
    result = {}
    for (language, name), data in sorted(groups.items()):
        count = data["draft_rounds"]
        proposed = data["proposed"]
        result.setdefault(language, {})[name] = {
            **data,
            "accepted_fraction": data["matched_prefix_tokens"] / proposed if proposed else None,
            "mean_committed_per_draft_round": (data["matched_prefix_tokens"] + data["corrections"]) / count if count else None,
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prefix", nargs="+", type=int, default=[11528, 8453, 151704])
    parser.add_argument("--width", default=4, type=int)
    parser.add_argument("--orders", nargs="+", type=int, default=[1, 2, 3])
    args = parser.parse_args()
    if args.width < 1 or any(order < 1 for order in args.orders) or any(token < 0 for token in args.prefix):
        parser.error("width and n-gram orders must be positive, prefix token IDs non-negative")
    rows = [json.loads(line) for line in args.tape.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows:
        raise ValueError("No AR1 utterance evidence")
    result = {
        "utterances": len(rows),
        "prefix": args.prefix,
        "width": args.width,
        "groups": report(rows, args.prefix, args.width, args.orders),
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["groups"]["all"], indent=2))


if __name__ == "__main__":
    main()
