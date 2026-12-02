"""Audit Qwen strict-admission and SDK interruption logs against a frozen AR1 tape."""
import argparse
from collections import defaultdict
import json
from pathlib import Path


EOS_IDS = {151643, 151645}
SIGNAL_STATUS = {"cancel": 6031, "deadline": 6033}
NATIVE_KV_CODES = 14_680_064


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_log(path):
    fields = defaultdict(list)
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, *values = line.split(",")
        fields[key].append(values)
    return fields


def only(fields, key):
    require(len(fields.get(key, [])) == 1, f"Expected one {key} record")
    return fields[key][0]


def integer_rows(fields, key):
    return [tuple(map(int, row)) for row in fields[key]]


def check_reference(fields, tape, slots):
    stop, ids = tape.read_text(encoding="utf-8-sig").strip().splitlines()
    tokens = list(map(int, ids.split()))
    require(tokens and stop in ("EOS", "CAPACITY", "LIMIT"), "Invalid frozen tape")
    native_tokens = [(int(i), int(token)) for i, token, _ in fields["token"]]
    require(native_tokens == list(enumerate(tokens)), "Independent AR1 token trace differs from frozen tape")
    prompt, = map(int, only(fields, "prompt_rows"))
    native_stop, = only(fields, "stop")
    if stop == "EOS":
        require(native_stop == "eos" and tokens[-1] in EOS_IDS, "Independent AR1 EOS mismatch")
        require(not fields.get("limit_reason"), "Unexpected budget reason for EOS")
    else:
        require(native_stop == "limit" and tokens[-1] not in EOS_IDS, "Independent AR1 budget stop mismatch")
        reason, = only(fields, "limit_reason")
        require(reason in ("max_new", "context_capacity"), "Invalid native limit reason")
        if reason == "context_capacity":
            require(prompt + len(tokens) == slots, "Context capacity mismatch")
            # A frozen LIMIT tape covers either native budget reason.
            stop = "CAPACITY"
        else:
            require(stop == "LIMIT", "Capacity tape conflicts with native request limit")
    require(prompt + len(tokens) <= slots, "Frozen tape would exceed the context")
    require(not (set(tokens[:-1]) & EOS_IDS), "Premature EOS in the frozen tape")
    return stop, tokens, prompt


def check_windows(fields, admissions, prompt):
    cursor = 1
    for slot, visible, accepted, end in integer_rows(fields, "continuous_round"):
        require(slot == prompt + cursor - 1 and 0 < visible <= 4, "Invalid strict window position or width")
        consumed = end - cursor
        require(0 <= accepted <= consumed <= visible and consumed - accepted <= 1,
                "Invalid strict commit cursor")
        wave = admissions[cursor - 1:end - 1]
        require(len(wave) == end - cursor and wave, "Missing window admission rows")
        require(all(draft == native for _, draft, _, native in wave[:accepted]), "Accepted draft differs from AR1")
        if consumed > accepted:
            require(wave[-1][1] != wave[-1][3], "Correction did not reject a candidate")
        if consumed == accepted or wave[-1][3] in EOS_IDS:
            require(consumed == visible, "Unexplained visible lanes after a complete window or EOS")
        cursor = end
    require(cursor == len(admissions) + 1, "Missing admission window or cursor advanced past observed rows")
    return cursor


def check_interruption(fields, mode, cursor, tokens, prompt):
    kind, index, block, status, trigger, elapsed = only(fields, "interrupt_graph")
    require((kind, int(index), int(block), int(status), int(trigger)) ==
            (mode, cursor + 1, 3, SIGNAL_STATUS[mode], 0) and float(elapsed) > 0,
            "Unexpected SDK signal result or interruption site")
    require(integer_rows(fields, "interrupt_block_slot") == [(i, int(i < 3)) for i in range(7)],
            "Interrupted row did not have the expected partial KV writes")
    kind, position, slot, count, changed, checked, deadline = only(fields, "interrupt_restore")
    require((kind, int(position), int(slot), int(count), int(checked)) ==
            (mode, cursor, prompt + cursor - 1, 1, NATIVE_KV_CODES) and 0 < int(changed) <= NATIVE_KV_CODES,
            "Incorrect rollback location, publication cursor or coverage")
    require((float(deadline) >= 1 if mode == "deadline" else float(deadline) == -1),
            "Missing deadline or invalid cancel timing")
    require(integer_rows(fields, "interrupt_pending") == [(cursor, tokens[cursor])],
            "Expected exactly one tentative row before rollback")
    recovery = integer_rows(fields, "interrupt_recovery")
    require(recovery == list(enumerate(tokens[cursor:], start=cursor)), "Diagnostic recovery differs from AR1")
    return dict(mode=mode, graph_status=int(status), graph_ms=float(elapsed), changed_kv_codes=int(changed),
                checked_kv_codes=int(checked), diagnostic_recovery_tokens=len(recovery))


def audit(fields, tape, slots, injected=None, mode=None):
    stop, tokens, prompt = check_reference(fields, tape, slots)
    first, = map(int, only(fields, "strict_first"))
    require(first == tokens[0], "First strict token differs from AR1")
    admissions = integer_rows(fields, "strict_admission")
    native = [first, *(token for _, _, _, token in admissions)]
    require([i for i, _, _, _ in admissions] == list(range(1, len(native))) and native == tokens[:len(native)],
            "Strict admission positions or AR1 decisions differ from the frozen tape")
    require(integer_rows(fields, "continuous_verify") ==
            [(i, native, draft, native) for i, draft, _, native in admissions], "Admission and commit traces differ")
    cursor = check_windows(fields, admissions, prompt)
    drift = [i for i, _, shadow, native in admissions if shadow != native]
    false_accepts = [i for i, draft, shadow, native in admissions if draft == shadow != native]
    corrections = [(i, native, native) for i, draft, _, native in admissions if draft != native]
    require(integer_rows(fields, "continuous_correction") == corrections, "AR1 correction trace differs")
    drifts, blocked, agreed, _ = only(fields, "strict_summary")
    require((int(drifts), int(blocked), int(agreed)) ==
            (len(drift), len(false_accepts), sum(draft == shadow == native for _, draft, shadow, native in admissions)),
            "Strict summary disagrees with the actual admissions")
    count, target, errors, ending, rejects, native_matches, injection, _ = only(fields, "continuous_summary")
    require((int(count), int(target), int(errors), ending, int(rejects)) ==
            (len(tokens), 0, 0, stop, len(corrections)), "Final reference token count or stop differs")
    require(int(native_matches) == len(tokens) - 1 - len(corrections), "Native draft match count differs")
    require(bool(int(injection)) == (injected is not None), "Missing or unplanned injection")
    if injected is not None:
        index, candidate = injected
        require(any(i == index and draft == candidate != native for i, draft, _, native in admissions),
                "Planned wrong token did not reach admission")
    report = dict(stop=stop, tokens=len(tokens), published_cursor=cursor, shadow_drift_indices=drift,
                  shadow_false_accept_indices=false_accepts, corrections=[i for i, _, _ in corrections])
    if mode is None:
        require(cursor == len(tokens) and not any(key.startswith("interrupt_") for key in fields),
                "Incomplete run or unexpected interruption")
    else:
        require(cursor < len(tokens), "No uncommitted suffix remained at interruption")
        report["interruption"] = check_interruption(fields, mode, cursor, tokens, prompt)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--slots", type=int, default=256)
    parser.add_argument("--inject", nargs=2, type=int, metavar=("INDEX", "TOKEN"))
    parser.add_argument("--expect-interruption", choices=SIGNAL_STATUS)
    parser.add_argument("--reject-on-shadow-drift", action="store_true")
    args = parser.parse_args()
    try:
        report = audit(read_log(args.log), args.tape, args.slots, args.inject, args.expect_interruption)
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(report, indent=2))
    if args.reject_on_shadow_drift and report["shadow_drift_indices"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
