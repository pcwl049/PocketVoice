"""Replay fixed-width CTC proposals against frozen GLM AR1 token tapes."""
import argparse
import csv
import json
from pathlib import Path
import re
import statistics


def replay(target, draft, budget, repeat):
    offset = 0
    windows = []
    while offset < len(target):
        # Only an already published token may re-enable a proposal after a rejection.
        eligible = offset == 0 or (repeat and offset < len(draft) and target[offset - 1] == draft[offset - 1])
        proposal = []
        if eligible:
            for token in draft[offset:min(offset + 4, budget)]:
                if token < 0 or token >= 59264 or token in (59246, 59253, 59255):
                    break
                proposal.append(token)
        if len(proposal) < 2:
            offset += 1
            continue
        matched = 0
        for token in proposal:
            if target[offset + matched] != token:
                break
            matched += 1
        correction = target[offset + matched] if matched < len(proposal) else -1
        windows.append([offset, len(proposal), matched, correction, *proposal])
        offset += matched + int(correction != -1)
    return windows


def evaluate(path, repeated):
    log = path.read_text(encoding="utf-8")
    if path.suffix == ".csv":
        match = re.fullmatch(r"fixture_budget,(\d+),(\d+),4", log.splitlines()[0])
    else:
        match = re.search(r"/fixture-[^ ]+ (\d+) (\d+) [^ ]+\.tape 4 ", log)
    if match is None:
        raise ValueError(f"Missing AR4 fixture and budget in {path}")
    prompt, maximum = map(int, match.groups())
    budget = min(128 - prompt, maximum)
    raw = list(csv.reader(log.splitlines()))
    tape = list(csv.reader(path.with_suffix(".tape").read_text().splitlines()))
    tokens = [int(row[2]) for row in tape if row[0] == "token"]
    if tape[:-1] != [["token", str(i), str(t)] for i, t in enumerate(tokens)] or tape[-1][0] != "stop":
        raise ValueError(f"Unexpected frozen token positions in {path.stem}")
    stop = tape[-1][1]
    if not tokens or len(tokens) > budget or (stop == "eos") != (tokens[-1] in (59246, 59253, 59255)):
        raise ValueError(f"Invalid frozen stop or token count for {path.stem}")
    arms = []
    for arm in range(4):
        def rows(key):
            return [row[2:] for row in raw if row[:2] == [key, str(arm)]]
        summary, = rows("live_summary")
        mode, count, reason, exact, decode, draft_ms, trials, proposals, accepted, rejects = summary
        if (int(count), reason, int(exact)) != (len(tokens), stop, 1):
            raise ValueError(f"Arm {arm} did not match {path.stem}")
        if [[int(i), int(t)] for i, t in rows("live_token")] != list(map(list, enumerate(tokens))):
            raise ValueError("Published tokens differ from the independent tape")
        timing, = rows("ctc_timing")
        audio, prefill, generation, complete, ready, ctc, tokenize = map(float, timing)
        data = dict(mode=mode, tokens=int(count), stop=reason, proposed=int(proposals),
                    accepted=int(accepted), corrections=int(rejects), audio_ms=audio, prefill_ms=prefill, decode_ms=float(decode),
                    warm_ms=complete, join_ms=complete-generation, ready=bool(ready))
        if mode == "B":
            if not ready:
                raise ValueError("Expected a ready CTC transcript in this archive")
            ids, = rows("ctc_ids")
            draft = list(map(int, ids))
            first = replay(tokens, draft, budget, False)
            reuse = replay(tokens, draft, budget, True)
            expected = reuse if repeated else first
            if expected != [list(map(int, values)) for values in rows("live_window")]:
                raise ValueError("Replay differs from the measured verifier")
            if (len(expected), sum(w[1] for w in expected), sum(w[2] for w in expected),
                    sum(w[3] != -1 for w in expected)) != tuple(map(int, (trials, proposals, accepted, rejects))):
                raise ValueError("Window totals differ from the device summary")
            data["ctc_ms"] = ctc + tokenize
            data["first_window"] = first
            data["repeated_windows_offline"] = reuse
        arms.append(data)
    pairs = []
    for first, second in (arms[:2], arms[2:]):
        a, b = sorted((first, second), key=lambda arm: arm["mode"])
        if (a["mode"], b["mode"]) != ("A", "B"):
            raise ValueError("Unpaired observations")
        decode_delta = b["decode_ms"] - a["decode_ms"]
        delta = b["warm_ms"] - a["warm_ms"]
        pairs.append(dict(order=first["mode"]+second["mode"], warm_delta_ms=delta,
                          warm_delta_pct=100*delta/a["warm_ms"],
                          decode_delta_pct=100*decode_delta/a["decode_ms"],
                          decode_delta_ms=decode_delta, other_delta_ms=delta-decode_delta,
                          decode_contribution_pct_of_a=100*decode_delta/a["warm_ms"],
                          a_decode_fraction=a["decode_ms"]/a["warm_ms"]))
    return dict(arms=arms, pairs=pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--repeated", action="store_true", help="audit measured repeated-window logs")
    args = parser.parse_args()
    files = sorted(args.archive.glob("*.log")) or sorted(args.archive.glob("*.csv"))
    cases = {p.stem: evaluate(p, args.repeated) for p in files}
    if len(cases) != 3:
        raise ValueError("Expected all three paired recordings")
    pairs = [row for case in cases.values() for row in case["pairs"]]
    warm_delta = [row["warm_delta_pct"] for row in pairs]
    result = dict(cases=cases, measured_windows="repeated" if args.repeated else "first",
                  median_paired_warm_delta_pct=statistics.median(warm_delta),
                  median_paired_decode_delta_pct=statistics.median(row["decode_delta_pct"] for row in pairs),
                  pairs_meeting_ten_percent=sum(delta <= -10 for delta in warm_delta),
                  median_decode_contribution_pct_of_a=statistics.median(
        row["decode_contribution_pct_of_a"] for row in pairs))
    result["modes"] = {}
    for mode in ("A", "B"):
        arms = [a for case in cases.values() for a in case["arms"] if a["mode"] == mode]
        warm = [a["warm_ms"] for a in arms]
        result["modes"][mode] = dict(
            arms=len(arms), tokens=sum(a["tokens"] for a in arms),
            eos=sum(a["stop"] == "eos" for a in arms), capacity=sum(a["stop"] == "capacity" for a in arms),
            proposed=sum(a["proposed"] for a in arms), accepted=sum(a["accepted"] for a in arms),
            corrections=sum(a["corrections"] for a in arms), warm_p50_ms=statistics.median(warm),
            warm_p95_ms=statistics.quantiles(warm, n=100, method="inclusive")[94])
    args.output.write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    for name, case in cases.items():
        b = next(row for row in case["arms"] if row["mode"]=="B")
        print(name, [(w[0], w[1], w[2]) for w in b["repeated_windows_offline"]], case["pairs"])
    print(result["median_decode_contribution_pct_of_a"])


if __name__ == "__main__":
    main()
