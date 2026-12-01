"""Reconstruct GLM batch commits and native corrections from archived runner logs."""
import argparse
import hashlib
import json
from pathlib import Path


EOS_IDS = {59246, 59253, 59255}
KV_CODES_PER_SLOT = 7 * 8 * 4 * 128
CONTEXT_SLOTS = 128


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_case_file(directory, tag, suffix, receipt):
    name = f"{tag}.{suffix}"
    data = (directory / name).read_bytes()
    expected = receipt.get("sha256", {}).get(name)
    if suffix != "log":
        require(expected is not None, f"Missing device receipt fingerprint for {name}")
    if expected is not None:
        require(hashlib.sha256(data).hexdigest() == expected, f"{name} differs from its device receipt")
    return data.decode("utf-8").splitlines()


def audit_case(directory, tag, receipt, shared):
    width, count, stop = (receipt[key] for key in ("width", "tokens", "stop"))
    require(width in (2, 4, 8) and count > 0 and stop in ("eos", "limit", "capacity"),
            "Invalid run dimensions")
    require(receipt["pass_exact"] and receipt["returncode"] == 0, "The device run failed")
    tape = read_case_file(directory, tag, "tape", receipt)
    indexed = [list(map(int, line.split(",")[1:])) for line in tape[:-1] if line.startswith("token,")]
    require(len(tape) == count + 1 and len(indexed) == count and tape[-1] == f"stop,{stop}", "Incomplete tape")
    tokens = [token for _, token in indexed]
    require([index for index, _ in indexed] == list(range(count)), "Invalid tape indices")
    require(all(0 <= token < 59264 for token in tokens), "Token outside the GLM vocabulary")
    require(not (EOS_IDS & set(tokens[:-1])) and ((tokens[-1] in EOS_IDS) == (stop == "eos")), "Invalid EOS")
    plan = {int(index): int(token) for index, token in receipt["candidate_plan"].items()}
    plan_lines = [tuple(map(int, line.split())) for line in read_case_file(directory, tag, "plan", receipt)]
    require(list(plan.items()) == plan_lines and plan, "Injection plan differs from the device receipt")
    require(all(0 <= index < count and 0 <= token < 59264 and token != tokens[index]
                for index, token in plan.items()), "Invalid injected token")

    log = read_case_file(directory, tag, "log", receipt)
    stops = [index for index, line in enumerate(log) if line.startswith("stop,")]
    require(len(stops) == 1 and log[stops[0]] == f"stop,{stop},exact", "Missing exact oracle stop")
    standalone = log[:stops[0]]
    require(("context_layout,shared" in standalone) == shared, "Unexpected Context layout")
    if shared:
        require(width == 4 and [line.split(",")[1] for line in standalone if line.startswith("shared_decoder,")]
                == list(map(str, range(7))), "Missing shared Decoder binding evidence")
    native = [tuple(map(int, line.split(",")[1:])) for line in standalone if line.startswith("row,1,")]
    require(len(native) == count, "Incomplete independent AR1 trace")
    position = native[0][2]
    require(0 <= position and position + count <= CONTEXT_SLOTS, "Invalid absolute position")
    for index, token in enumerate(tokens):
        eos = int(token in EOS_IDS)
        require(native[index] == (1, index, position + index, index, 0, 1, token, token, eos, eos, 1),
                f"Independent AR1 row {index} differs")

    cursor = accepted_total = windows = before_codes = after_codes = 0
    corrected = []
    pending = {"row": [], "chain_injected": [], "chain_correction": [], "chain_reject_kv": []}
    for line in log[stops[0] + 1:]:
        key, *fields = line.split(",")
        if key in pending:
            pending[key].append(tuple(map(int, fields)))
        if key != "chain_round":
            continue
        slot, valid, accepted, rejected = map(int, fields)
        require(slot == position + cursor and valid == min(width, count - cursor), "Incorrect window position")
        require(valid > 0 and 0 <= accepted <= valid and rejected == int(accepted < valid),
                "Incorrect accepted prefix")
        expected_rows = []
        for lane in range(accepted):
            index = cursor + lane
            token = tokens[index]
            eos = int(token in EOS_IDS)
            expected_rows.append((width, index, slot + lane, cursor, lane, valid, token, token, eos, eos, 1))
        require(pending["row"] == expected_rows, "Published rows differ from the frozen tape")
        injections = [(index, index - cursor, plan[index]) for index in range(cursor, cursor + valid) if index in plan]
        require(pending["chain_injected"] == injections, "Actual injections differ from the window plan")
        if rejected:
            index = cursor + accepted
            before = (CONTEXT_SLOTS - accepted) * KV_CODES_PER_SLOT
            after = before - KV_CODES_PER_SLOT
            require(injections and injections[0][0] == index, "Correction did not reach its planned injection")
            require(pending["chain_correction"] == [(index, tokens[index], tokens[index])], "Wrong correction token")
            require(pending["chain_reject_kv"] == [(index, accepted, before, after)], "Wrong protected KV coverage")
            corrected.append(index)
            before_codes += before
            after_codes += after
        else:
            require(not (injections or pending["chain_correction"] or pending["chain_reject_kv"]),
                    "Unexpected correction or accepted wrong injection")
        cursor += accepted + rejected
        accepted_total += accepted
        windows += 1
        for rows in pending.values():
            rows.clear()
    require(not any(pending.values()) and cursor == count and corrected == list(plan), "Incomplete chain execution")
    chain_totals = [line.split(",")[1:6] for line in log if line.startswith("chain_summary,")]
    require(chain_totals == [[str(width), str(count), str(len(plan)), stop, "0"]], "Invalid chain summary")
    return dict(windows=windows, tokens=cursor, accepted_batch=accepted_total, corrected=corrected,
                untouched_before_correction=before_codes, untouched_after_correction=after_codes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="chain-reject or shared-chain-reject archive")
    parser.add_argument("--layout", required=True, choices=("split", "shared"))
    parser.add_argument("--expect-cases", required=True, type=int)
    args = parser.parse_args()
    manifest = json.loads((args.archive / "summary.json").read_text(encoding="utf-8"))
    require(0 < args.expect_cases == len(manifest["cases"]), "Wrong archived case count")
    report = {}
    for tag, receipt in manifest["cases"].items():
        try:
            report[tag] = audit_case(args.archive, tag, receipt, args.layout == "shared")
        except ValueError as error:
            parser.exit(1, f"{tag}: {error}\n")
    cases = report.values()
    result = dict(cases=report, total_windows=sum(row["windows"] for row in cases),
                  total_tokens=sum(row["tokens"] for row in cases),
                  batch_committed=sum(row["accepted_batch"] for row in cases),
                  corrections=sum(len(row["corrected"]) for row in cases),
                  untouched_kv_codes_before=sum(row["untouched_before_correction"] for row in cases),
                  untouched_kv_codes_after=sum(row["untouched_after_correction"] for row in cases))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
