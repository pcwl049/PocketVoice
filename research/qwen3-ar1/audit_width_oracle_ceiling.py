"""Measure the optimistic scheduling ceiling over recorded exact Qwen windows."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
from statistics import median

from audit_qwen_oracle_matrix import groups, take_row


WIDTHS = (2, 4, 8)


def solve(native, windows, allowed):
    count = len(native)
    costs = [0.0] * (count + 1)
    selection = [None] * count
    for start in range(count - 1, 0, -1):
        options = [(1, 1, native[start])]
        options.extend(edge for edge in windows.get(start, []) if edge[0] in allowed)
        selection[start] = min(options, key=lambda edge: edge[2] + costs[start + edge[1]])
        _, length, cost = selection[start]
        costs[start] = cost + costs[start + length]
    schedule = Counter()
    start = 1
    while start < count:
        width, length, _ = selection[start]
        schedule[width] += 1
        start += length
    return dict(decode_ms=round(costs[1], 3), windows_by_width=dict(sorted(schedule.items())))


def aligned_requests(folders, pattern):
    arms = {}
    for width, folder in zip(WIDTHS, folders, strict=True):
        arm = {}
        for path in sorted(folder.glob(pattern)):
            for wav, data in groups(path).items():
                if wav in arm:
                    raise ValueError(f"Duplicate {wav} in AR{width}")
                take_row(wav, data, path, width, None, False)
                arm[wav] = (path, data)
        arms[width] = arm
    files = set(arms[2])
    if not files or any(set(arm) != files for arm in arms.values()):
        raise ValueError("Widths must cover the same recordings")

    for wav in sorted(files):
        sources = {str(w): arms[w][wav][0].name for w in WIDTHS}
        data = [arms[w][wav][1] for w in WIDTHS]
        tape = [row[:2] for row in data[0]["token"]]
        for arm in data[1:]:
            if ([row[:2] for row in arm["token"]] != tape
                    or any(arm[key] != data[0][key] for key in ("stop", "limit_reason", "prompt_rows"))):
                raise ValueError(f"Widths disagree on native token history or stop condition: {wav}")
        times = [[float(row[2]) for row in arm["token"]] for arm in data]
        if any(not math.isfinite(ms) or ms <= 0 for arm in times for ms in arm):
            raise ValueError(f"Invalid native timing: {wav}")
        native = [median(ms) for ms in zip(*times, strict=True)]
        attempts = defaultdict(list)
        for width, arm in zip(WIDTHS, data, strict=True):
            for start, length, prefix, *stages in arm["oracle_round"]:
                start, length, prefix = map(int, (start, length, prefix))
                attempts[start].append((width, length, float(stages[-1]), prefix == length))
        yield wav, sources, native, attempts


def audit(folders, pattern):
    report = {}
    for wav, sources, native, attempts in aligned_requests(folders, pattern):
        windows = {start: [(width, length, cost) for width, length, cost, exact in edges if exact]
                   for start, edges in attempts.items()}
        rejected = sum(not edge[3] for edges in attempts.values() for edge in edges)
        report[wav] = dict(raw_logs=sources, native_ms=round(sum(native[1:]), 3), rejected_windows=rejected,
                           schedules={str(width): solve(native, windows, {width}) for width in WIDTHS},
                           dynamic=solve(native, windows, set(WIDTHS)))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", metavar="LOGS", type=Path, nargs=3, help="AR2, AR4, AR8 logs in order")
    parser.add_argument("--glob", default="validation-*.wav.log")
    args = parser.parse_args()
    print(json.dumps(audit(args.folders, args.glob), indent=2))
