"""Price fixed-width DFlash replay windows using the same WAV's native AR1 token timers."""
import argparse
import json
from pathlib import Path


def budget(case, log):
    records = [line.split(",") for line in log.read_text(encoding="utf-8-sig").splitlines()]
    tokens = [(int(r[1]), int(r[2]), float(r[3])) for r in records if r[0] == "token"]
    truth = case["reference_tokens"]
    if [(i, t) for i, t, _ in tokens] != list(enumerate(truth)):
        raise ValueError("Native trace differs from the draft target")
    wav, = [r[1] for r in records if r[0] == "wav"]
    wall, = [float(r[1]) for r in records if r[0] == "warm_wall_ms"]
    if wav != case["wav"] or wall != case["native_warm_wall_ms"]:
        raise ValueError("Native timing run identity differs")
    start = 0
    windows = []
    for row in case["rounds"]:
        candidates = row["candidates"]
        expected = truth[start+1:start+1+len(candidates)]
        accepted = next((i for i, (a, b) in enumerate(zip(candidates, expected)) if a != b), len(expected))
        if (row["anchor_index"], row["accepted"], row["eligible"]) != (start, accepted, len(expected)):
            raise ValueError("Draft window differs from the verified target prefix")
        count = accepted + int(accepted < len(expected))
        if not count:
            raise ValueError("Window committed no tokens")
        elapsed = sum(ms for _, _, ms in tokens[start+1:start+1+count])
        windows.append(dict(anchor=start, committed=count, native_decode_ms=elapsed))
        start += count
    if start != len(tokens)-1:
        raise ValueError("Windows do not account for all tokens after the first")
    total = sum(w["native_decode_ms"] for w in windows)
    return dict(wav=wav, windows=windows, post_first_committed=start, native_warm_ms=wall,
                fixed_ms=wall-total, mean_break_even_ms=total/len(windows),
                mean_budget_for_10pct_wall_reduction_ms=(total-0.1*wall)/len(windows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay", type=Path)
    parser.add_argument("native_logs", type=Path)
    args = parser.parse_args()
    cases = json.loads(args.replay.read_text(encoding="utf-8"))["cases"]
    print(json.dumps([budget(c, args.native_logs / c["native_log"]) for c in cases], indent=2))
