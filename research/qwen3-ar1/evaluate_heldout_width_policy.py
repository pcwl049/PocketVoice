"""Replay a width choice fitted on different recordings with rejected attempts charged."""
import argparse
from collections import Counter
import json
from pathlib import Path

from audit_width_oracle_ceiling import WIDTHS, aligned_requests


def fit(requests):
    native_total = Counter()
    attempt_total = Counter()
    for _, _, native, attempts in requests:
        for start, edges in attempts.items():
            for width, length, cost, exact in edges:
                if length == width:
                    baseline = sum(native[start:start+length])
                    native_total[width] += baseline
                    attempt_total[width] += cost + (0 if exact else baseline)
    if any(not native_total[width] for width in WIDTHS):
        raise ValueError("Training data has no full window for at least one width")
    return {width: attempt_total[width] / native_total[width] for width in WIDTHS}


def replay(native, attempts, ratios):
    position = 1
    elapsed = 0.0
    widths = Counter()
    rejected = 0
    while position < len(native):
        choices = [(width, length, cost, exact) for width, length, cost, exact in attempts.get(position, ())
                   if length == width and ratios.get(width, 1) < 1]
        if not choices:
            widths[1] += 1
            elapsed += native[position]
            position += 1
            continue
        width, length, cost, exact = min(choices, key=lambda edge: ratios[edge[0]])
        widths[width] += 1
        elapsed += cost
        if not exact:
            rejected += 1
            elapsed += sum(native[position:position+length])
        position += length
    return dict(decode_ms=round(elapsed, 3), rejected_windows=rejected,
                windows_by_width=dict(sorted(widths.items())))


def evaluate(training, heldout):
    if {row[0] for row in training} & {row[0] for row in heldout}:
        raise ValueError("Training and held-out recordings overlap")
    ratios = fit(training)
    results = {}
    for wav, _, native, attempts in heldout:
        results[wav] = dict(native_ms=round(sum(native[1:]), 3), dynamic=replay(native, attempts, ratios),
                            fixed={width: replay(native, attempts, {width: 0}) for width in WIDTHS})
    return dict(training=[row[0] for row in training], training_cost_ratio=ratios, heldout=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", nargs=3, type=Path, required=True, metavar="LOGS")
    parser.add_argument("--heldout", nargs=3, type=Path, required=True, metavar="LOGS")
    args = parser.parse_args()
    train = list(aligned_requests(args.train, "validation-*.wav.log"))
    heldout = list(aligned_requests(args.heldout, "*.wav.log"))
    print(json.dumps(evaluate(train, heldout), indent=2))
