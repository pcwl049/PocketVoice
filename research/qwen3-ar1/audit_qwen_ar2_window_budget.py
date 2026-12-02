"""Align Qwen AR2 oracle windows with their independently measured AR1 steps."""
import argparse
import json
import math
from pathlib import Path

from audit_qwen_oracle_matrix import groups


def measure(path):
    (data,) = groups(path).values()
    tokens = [(int(i), int(token), float(ms)) for i, token, ms in data["token"]]
    prompt = int(data["prompt_rows"][0][0])
    summary, = data["hybrid_summary"]
    if (summary[1:3] != [str(len(tokens)), "0"] or summary[5:] != ["0", "0", "0"]
            or summary[3].lower() != data["stop"][0][0]
            or [i for i, _, _ in tokens] != list(range(len(tokens)))
            or int(data["hybrid_first"][0][0]) != tokens[0][1]):
        raise ValueError(f"Expected an exact, uninjected request: {path}")
    candidate_rows = [[int(value) for value in row] for row in data["hybrid_candidate"]]
    if candidate_rows != [[i, token, token, token] for i, token, _ in tokens[1:]]:
        raise ValueError(f"Verifier and frozen AR1 tokens differ: {path}")
    windows = []
    cursor = 1
    for sync, window in zip(data["hybrid_kv_sync"], data["hybrid_round"], strict=True):
        position, width, accepted = map(int, window[:3])
        if (int(sync[0]) != cursor or position != prompt+cursor-1 or int(sync[2]) != position
                or width not in (1, 2) or accepted != width or int(window[-1]) != 0
                or cursor+width > len(tokens)):
            raise ValueError(f"Window and committed token positions differ: {path}")
        native = sum(ms for _, _, ms in tokens[cursor:cursor+width])
        hybrid = float(window[5])
        if not all(math.isfinite(v) and v > 0 for v in (native, hybrid)):
            raise ValueError(f"Invalid stage time: {path}")
        windows.append(dict(first=cursor, width=width, native_ms=native, verifier_ms=hybrid,
                            draft_budget_ms=native-hybrid))
        cursor += width
    if cursor != len(tokens):
        raise ValueError(f"Unaccounted native tokens: {path}")
    reason = data["limit_reason"][0][0] if data["limit_reason"] else data["stop"][0][0]
    return dict(stop=reason, windows=windows, native_ms=sum(w["native_ms"] for w in windows),
                hybrid_ms=float(summary[4]))


def summarize(windows):
    native = sum(w["native_ms"] for w in windows)
    verifier = sum(w["verifier_ms"] for w in windows)
    return dict(windows=len(windows), positive=sum(w["draft_budget_ms"] > 0 for w in windows),
                native_ms=native, verifier_ms=verifier, draft_budget_ms=native-verifier,
                positive_only_budget_ms=sum(max(0, w["draft_budget_ms"]) for w in windows))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("arm", choices=("scalar", "table", "incremental"))
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    cases = {p.stem: measure(p) for p in sorted(args.directory.glob(f"{args.arm}-*.wav.log"))}
    if len(cases) != 7:
        raise ValueError("Expected seven independent recordings")
    windows = [w for case in cases.values() for w in case["windows"]]
    widths = {str(k): summarize([w for w in windows if w["width"] == k]) for k in (1, 2)}
    native = sum(c["native_ms"] for c in cases.values())
    hybrid = sum(c["hybrid_ms"] for c in cases.values())
    for case in cases.values():
        # Give the router perfect foresight and charge nothing for drafting or switching.
        saved = sum(max(0, w["draft_budget_ms"]) for w in case["windows"])
        case["hindsight_decode_saving_pct"] = 100 * saved / case["native_ms"]
    capacity_tail_budget = sum(c["windows"][-1]["draft_budget_ms"] for c in cases.values()
                               if c["stop"] == "context_capacity" and c["windows"][-1]["width"] == 1)
    report = dict(capacity_tail_fallback_estimated_budget_ms=native-hybrid-capacity_tail_budget,
                  cases=cases, widths=widths, native_ms=native, hybrid_ms=hybrid,
                  request_draft_budget_ms=native-hybrid,
                  outside_windows_ms=hybrid-sum(w["verifier_ms"] for w in windows),
                  hindsight_decode_saving_pct=100*summarize(windows)["positive_only_budget_ms"]/native)
    args.output.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, indent=2))


if __name__ == "__main__":
    main()
