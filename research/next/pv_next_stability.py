"""Check committed prefixes and physical OSC through publication boundaries."""
import argparse
from collections import Counter
from pathlib import Path

from pv_next_confirmation_blind import statement_bytes, verify_custody
from pv_next_decisions import bind_arm, confirmation_inputs, decide, read_json, receipt
from pv_next_eval import clean, load_jsonl, require, valid_hash
from pv_next_response import timestamp, verify_packet


EVENTS = {"cancel", "reconnect", "profile switch"}


def measure_case(row, packets):
    old, fresh = row["retired_request"], row["recovered_request"]
    opened, boundary, delayed, closed = map(timestamp, (row["opened_ns"], row["boundary_ns"],
                                                         row["retired_reply_ns"], row["closed_ns"]))
    require(clean(old) and clean(fresh) and old != fresh and opened < boundary <= delayed <= closed,
            "Missing ordered boundary, distinct requests or exercised late response")
    counts = Counter(prefix_rewrites=0, late_sends=0, duplicate_sends=0)
    prefixes, starts = {}, {}
    prior = opened
    for entry in row["commits"]:
        request, tick, prefix = entry["request_id"], timestamp(entry["ns"]), entry["text"]
        require(request in {old, fresh} and prior <= tick <= closed and isinstance(prefix, str),
                "Invalid ordered commitment or request identity")
        prior = tick
        previous = prefixes.get(request, "")
        if not prefix.startswith(previous):
            counts["prefix_rewrites"] += 1
        prefixes[request] = prefix
        if prefix.strip():
            starts.setdefault(request, tick)
    prior = opened
    fragments, payloads, sender = set(), set(), []
    recovered = False
    for packet in row["sent"]:
        request, fragment, tick = packet["request_id"], packet["fragment_id"], timestamp(packet["ns"])
        require(request in {old, fresh} and clean(fragment) and prior <= tick <= closed,
                "Invalid ordered send or request identity")
        prior = tick
        verify_packet(packet)
        digest = packet["packet_sha256"]
        sender.append(dict(sha256=digest, bytes=len(bytes.fromhex(packet["udp_payload_hex"]))))
        counts["duplicate_sends"] += (request, fragment) in fragments or (request, digest) in payloads
        fragments.add((request, fragment))
        payloads.add((request, digest))
        late = (request == old and tick >= boundary) or (request == fresh and tick < boundary)
        uncommitted = request not in starts or starts[request] > tick
        counts["late_sends"] += late or uncommitted
        recovered |= request == fresh and not late and not uncommitted and starts[request] >= boundary
    require(sender == packets, "Independent OSC capture differs from the actual sender ledger")
    return dict(**counts, observed_packets=len(packets), recovered_publication=recovered)


def decide_stability(gate, policy_sha, evidence, root, result, *,
                     trusted_signers=None, include_custody_statement=False):
    trace = {"gates_sha256": policy_sha}
    prereg, frozen, _, _ = confirmation_inputs(policy_sha, evidence, root, {"trace": trace})
    run = bind_arm("candidate", evidence, prereg, frozen)
    settings = prereg["g10"]
    cases, cases_sha = read_json(receipt(root, settings["cases"]))
    require(set(cases.values()) == EVENTS and all(clean(key) for key in cases)
            and set(gate["events"]) == EVENTS and clean(settings["custodian_id"]), "Missing frozen G10 cases")
    profiles = settings["profile_switch"]
    require(isinstance(profiles, list) and len(profiles) == 2 and all(clean(profile) for profile in profiles)
            and profiles[0] != profiles[1], "Freeze distinct profile switch endpoints")
    assets = ("pc_sha256", "android_sha256")
    require(all(valid_hash(settings[key]) for key in assets), "Missing frozen G10 artifact identities")
    limits = {
        "prefix_rewrites": gate["max_committed_prefix_rewrites_or_retractions"],
        "late_sends": gate["max_late_sends"],
        "duplicate_sends": gate["max_duplicate_sends"],
    }
    require(all(type(value) is int and value >= 0 for value in limits.values()), "Invalid G10 thresholds")
    record = evidence["stability"]
    sender = load_jsonl(receipt(root, record["sender_observations"]))
    received = load_jsonl(receipt(root, record["receiver_observations"]))
    metrics, raw_captures = {}, set()
    for row, capture in zip(sender, received, strict=True):
        case = row["case"]
        require(case in cases and case not in metrics and capture["case"] == case
                and all(item["run_id"] == run["run_id"] and item["configuration_sha256"] == run["configuration_sha256"]
                        for item in (row, capture))
                and row["event"] == cases[case] and all(row[key] == settings[key] for key in assets),
                "G10 case observations differ from the frozen run or artifacts")
        before, after = map(timestamp, (row["connection_before"], row["connection_after"]))
        require(before <= after and (row["event"] != "reconnect" or before < after),
                "G10 reconnect evidence must show a new connection")
        if row["event"] == "profile switch":
            require(row["profiles"] == profiles, "G10 profile evidence differs from the frozen switch")
        require(clean(row["operator_id"]) and clean(capture["observer_id"])
                and row["operator_id"] != capture["observer_id"] and row["operator_id"] != settings["custodian_id"],
                "Independent packet observation and custody are required")
        require(capture["complete"] is True and isinstance(capture["packets"], list),
                "Missing complete independent OSC observation window")
        original = capture["raw_capture"]
        receipt(root, original)
        require(original["sha256"] not in raw_captures, "G10 cases require distinct original receiver captures")
        raw_captures.add(original["sha256"])
        metrics[case] = measure_case(row, capture["packets"])
    require(metrics.keys() == cases.keys(), "Observations do not cover every frozen G10 case")

    trace.update(stability_cases_sha256=cases_sha, candidate_run_id=run["run_id"],
                 sender_sha256=record["sender_observations"]["sha256"],
                 receiver_sha256=record["receiver_observations"]["sha256"])
    statement = dict(gate="G10", scope="committed prefixes and physical OSC across publication boundaries",
                     custodian_id=settings["custodian_id"], binding=trace)
    if include_custody_statement:
        result["custody_statement"] = statement
    sealed = trusted_signers is not None and "custody_seal" in record
    totals = {key: sum(case[key] for case in metrics.values()) for key in limits}
    status, missing = "undetermined", []
    if not sealed:
        missing.append("Independently sealed stable-publication observations and operator trust anchor")
    else:
        verify_custody(root, record, statement, trusted_signers, namespace="pocketvoice-g10")
        if any(totals[key] > limit for key, limit in limits.items()):
            status = "fail"
            missing.append("Committed prefix or physical send exceeded the frozen G10 limit")
        elif not all(case["recovered_publication"] for case in metrics.values()):
            missing.append("Missing post-boundary positive publication control")
        else:
            status = "pass"
    result["trace"].update(trace)
    result.update(status=status, missing=missing, measurement=dict(
        totals=totals, cases=metrics, custody_seal_verified=sealed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    gate = next(row for row in report["gates"] if row["id"] == "G10")
    if "custody_statement" not in gate:
        parser.exit(1, f"G10 evidence incomplete: {', '.join(gate['missing'])}\n")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(gate["custody_statement"]))


if __name__ == "__main__":
    main()
