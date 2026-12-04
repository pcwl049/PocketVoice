"""Reconcile opt-in PC queue and physical UDP observations; localhost is diagnostic."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from pv_next_eval import clean, load_jsonl, require, valid_hash


def check_digest(value, enabled, required):
    if enabled and required:
        require(valid_hash(value), "Missing opted-in packet digest")
    else:
        require(value == "", "Content digest appeared outside its opted-in diagnostic scope")


def reconcile(records, received=None):
    require(len(records) >= 2, "Missing delivery audit header or trailer")
    header, trailer = records[0], records[-1]
    require(header.get("type") == "header" and header.get("schema_version") == 3
            and type(header.get("content_hashes")) is int and header["content_hashes"] in {0, 1}
            and type(header.get("qpc_frequency_hz")) is int and header["qpc_frequency_hz"] > 0,
            "Missing delivery audit format or clock")
    require(trailer.get("type") == "end" and trailer.get("capture_ok") == 1,
            "Missing successful timing audit closure")
    require(received is None or (isinstance(received, list) and len(received) > 0),
            "A receiver ledger must contain actual nonempty packet observations")
    digesting = bool(header["content_hashes"])
    audio, fragments, stable = defaultdict(list), defaultdict(list), {}
    datagrams = []
    for row in records[1:-1]:
        kind = row["type"]
        if kind in {"packet", "vad_window", "stage"}:
            continue
        require(type(row.get("qpc_ticks")) is int and row["qpc_ticks"] > 0 and
                type(row.get("segment")) is int and row["segment"] >= 0, "Invalid delivery event clock or segment")
        if kind == "audio_flow":
            require(clean(row["event"]) and type(row["connection"]) is int and row["connection"] > 0,
                    "Invalid negotiated audio event identity")
            if row["segment"]:
                audio[row["connection"], row["segment"]].append(row)
        elif kind == "stable_text":
            require(row["segment"] > 0 and row["segment"] not in stable and type(row["bytes"]) is int and row["bytes"] > 0,
                    "Repeated or invalid stable text commit")
            check_digest(row["text_sha256"], digesting, True)
            stable[row["segment"]] = row
        elif kind in {"fragment", "datagram"}:
            require(type(row["id"]) is int and row["id"] >= 0 and
                    type(row["paired_id"]) is int and row["paired_id"] >= 0, "Invalid fragment identity")
            if kind == "fragment":
                require(row["id"] > 0 or row["event"] == "formatter_duplicate", "Unkeyed logical fragment")
                check_digest(row["packet_sha256"], digesting, row["event"] in {"planned", "eligible"})
                if row["id"]:
                    fragments[row["id"]].append(row)
            else:
                require(row["id"] > 0 and type(row["sent"]) is int and row["sent"] in {0, 1}
                        and type(row["bytes"]) is int and row["bytes"] > 0
                        and row["send_id"] == len(datagrams) + 1, "Invalid physical send identity or outcome")
                check_digest(row["packet_sha256"], digesting, True)
                datagrams.append(row)
        else:
            raise ValueError("Unexpected delivery audit record")

    admitted = {}
    resolved = set()
    covered = set()
    ticks = header["qpc_frequency_hz"]
    for identifier, events in fragments.items():
        types = Counter(row["event"] for row in events)
        require(types["planned"] == 1 and types["admitted"] <= 1
                and len({event["segment"] for event in events}) == 1, "Invalid logical fragment plan")
        if types["admitted"]:
            admitted[identifier] = next(row for row in events if row["event"] == "admitted")
            if types["expired"] or types["cleared"] or types["session_ended"]:
                resolved.add(identifier)
    successful, text_ages = [], []
    used_attempts = set()
    unconfirmed_completions = 0
    for row in datagrams:
        identifier = row["id"]
        related = [identifier] + ([row["paired_id"]] if row["paired_id"] else [])
        require(len(set(related)) == len(related) and all(key in admitted for key in related),
                "Physical send was not admitted as a logical fragment")
        require(all(admitted[key]["segment"] == row["segment"] and
                    admitted[key]["qpc_ticks"] <= row["qpc_ticks"] for key in related),
                "Physical send precedes admission or crosses a publication")
        eligible = [(number, event) for number, event in enumerate(fragments[identifier])
                    if event["event"] == "eligible" and event["qpc_ticks"] <= row["qpc_ticks"]]
        require(eligible, "Physical packet has no eligible attempt")
        number, attempt = eligible[-1]
        require((identifier, number) not in used_attempts, "An eligible attempt was reused for more than one datagram")
        used_attempts.add((identifier, number))
        require(attempt["paired_id"] == row["paired_id"] and attempt["packet_sha256"] == row["packet_sha256"],
                "Physical packet differs from the actual eligible attempt")
        if row["sent"]:
            require(not covered.intersection(related), "Logical fragment sent more than once")
            successful.append(dict(sha256=row["packet_sha256"], bytes=row["bytes"]))
            covered.update(related)
            unconfirmed_completions += not any(
                event["event"] == "completed" and event["qpc_ticks"] >= row["qpc_ticks"]
                and event["paired_id"] == row["paired_id"] for event in fragments[identifier]
            )
            text_ages.extend((row["qpc_ticks"] - admitted[key]["qpc_ticks"]) * 1000 / ticks for key in related)
    require(not covered & resolved, "A delivered fragment also has a discard terminal")
    if received is not None:
        require(digesting and received == successful, "Local UDP receipt differs from successful physical sends")

    audio_ages = []
    audio_states = Counter()
    closed_audio = 0
    for (_, segment), events in audio.items():
        names = Counter(event["event"] for event in events)
        audio_states.update(names)
        if names["queued"] and names["sent"]:
            require(names["queued"] == names["sent"] == 1, "Repeated nominal audio queue or send event")
            queued = next(row for row in events if row["event"] == "queued")
            sent = next(row for row in events if row["event"] == "sent")
            require(queued["qpc_ticks"] <= sent["qpc_ticks"], "Audio completed sending before enqueue")
            audio_ages.append((sent["qpc_ticks"] - queued["qpc_ticks"]) * 1000 / ticks)
        required = ("queued", "send_begin", "sent", "reply_available", "text")
        allowed = {*required, "accepted", "staged"}
        if segment in stable and set(names) <= allowed and all(names[event] == 1 for event in required):
            marks = {row["event"]: row["qpc_ticks"] for row in events}
            sequence = [marks[event] for event in required[:-1]] + [stable[segment]["qpc_ticks"], marks["text"]]
            closed_audio += sequence == sorted(sequence)
    unresolved = len(admitted.keys() - resolved - covered)
    complete = (bool(audio and successful) and closed_audio == len(audio)
                and not unresolved and not resolved and not unconfirmed_completions)
    return dict(scope="PC delivery observations; independent localhost receipt does not prove VRChat display",
                content_hashes=digesting, pc_audio_events=dict(audio_states), audio_requests=len(audio),
                stable_commits=len(stable), admitted_fragments=len(admitted),
                discarded_fragments=len(resolved), delivered_fragments=len(covered),
                unresolved_fragments=unresolved, unconfirmed_completions=unconfirmed_completions,
                datagram_attempts=len(datagrams), successful_datagrams=len(successful),
                complete_pc_delivery=complete,
                local_receiver_matches=received is not None, max_audio_admission_to_write_ms=max(audio_ages, default=None),
                max_fragment_admission_to_send_ms=max(text_ages, default=None))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", required=True, type=Path)
    parser.add_argument("--receiver", type=Path)
    parser.add_argument("--require-complete", action="store_true", help="Reject an empty or incomplete PC delivery ledger")
    args = parser.parse_args()
    try:
        receiver = json.loads(args.receiver.read_text(encoding="utf-8")) if args.receiver else None
        require(not args.receiver or isinstance(receiver, list), "Expected a receiver packet array")
        report = reconcile(list(load_jsonl(args.audit)), receiver)
        require(not args.require_complete or report["complete_pc_delivery"], "PC delivery ledger was incomplete")
        print(json.dumps(report, indent=2))
    except (ValueError, KeyError, OSError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
