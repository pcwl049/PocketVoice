"""Recover the Windows pending audio and text lifecycles from a closed QPC audit."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from pv_next_delivery_audit import check_digest
from pv_next_eval import require


AUDIO_REMOVAL = {"sent": "completed", "expired": "expired", "disconnected_pending": "cancelled"}
REQUEST_TERMINALS = {
    "text", "no_text", "timeout", "disconnected_inflight", "device_busy", "device_invalid_audio",
    "device_capacity", "device_decode_failed", "device_stopped", "device_stage_unavailable",
}
AUDIO_OTHER = REQUEST_TERMINALS | {"legacy_send_begin", "legacy_sent", "write_failed", "accepted", "reply_available"}
TEXT_REMOVAL = {"expired": "expired", "cleared": "cancelled", "session_ended": "cancelled"}


def audio_lifecycle(rows):
    seen_connections, active, admitted = set(), set(), set()
    writes = set()
    pending, events, declined = {}, [], []
    for row in rows:
        connection, segment, kind, samples = (row[key] for key in ("connection", "segment", "event", "samples"))
        require(type(connection) is int and connection > 0 and type(segment) is int and segment >= 0
                and type(samples) is int and samples >= 0, "Invalid PC audio identity or amount")
        if kind == "connection_opened":
            require(segment == samples == 0 and connection not in seen_connections and not active,
                    "Repeated or invalid PC audio connection")
            seen_connections.add(connection)
            active.add(connection)
            continue
        require(connection in active, "PC audio observation outside its connection")
        if kind == "connection_closed":
            require(segment == samples == 0 and not any(key[0] == connection for key in pending),
                    "PC audio connection closed with unaccounted pending audio")
            active.remove(connection)
            continue
        require(segment > 0, "Missing PC audio segment")
        identity = connection, segment
        event = dict(queue="pc_audio_samples", id=f"{connection}:{segment}", qpc_ticks=row["qpc_ticks"],
                     raw_event=kind)
        if kind == "queued":
            require(samples > 0 and identity not in admitted, "Repeated or empty PC audio admission")
            admitted.add(identity)
            pending[identity] = samples
            events.append(dict(event, event="admitted", amount=samples))
        elif kind in AUDIO_REMOVAL:
            require(identity in pending and samples == pending[identity], "PC audio exit lacks its matching admission")
            require(identity == next(iter(pending)), "PC audio removed a job out of order")
            require(kind != "sent" or identity in writes, "PC audio send completed without a write start")
            pending.pop(identity)
            writes.discard(identity)
            events.append(dict(event, event=AUDIO_REMOVAL[kind]))
        elif kind in {"staged", "send_begin"}:
            require(identity in pending and samples == pending[identity] and identity == next(iter(pending)),
                    "PC audio write event lacks the queue head")
            if kind == "send_begin":
                require(identity not in writes, "Repeated unresolved PC audio write")
                writes.add(identity)
        elif kind == "write_failed" and identity in pending:
            require(identity in writes, "PC pending audio write failed without a write start")
            writes.remove(identity)
        elif kind == "rejected":
            declined.append(dict(event, offered_samples=samples))
        else:
            require(kind in AUDIO_OTHER, "Unknown PC audio flow event")
    require(not active and not pending, "Missing closure of an observed PC audio connection")
    return events, declined


def text_lifecycle(rows, digesting):
    plans, pending, events, declined = {}, {}, [], []
    seen = set()
    attempt = None
    datagram = None
    send_id = 0
    for row in rows:
        identifier, segment, paired = (row[key] for key in ("id", "segment", "paired_id"))
        require(all(type(key) is int and key >= 0 for key in (identifier, segment, paired)),
                "Invalid PC fragment identity")
        kind = row.get("event") if row["type"] == "fragment" else "datagram"
        check_digest(row["packet_sha256"], digesting, kind in {"planned", "eligible", "datagram"})
        if kind == "formatter_duplicate":
            require(identifier == paired == 0, "Unexpected queued ID on formatter duplicate")
            continue
        require(identifier > 0 and identifier != paired, "Missing or self-paired PC fragment ID")
        related = (identifier, paired) if paired else (identifier,)
        event = dict(queue="pc_text_fragments", id=str(identifier), qpc_ticks=row["qpc_ticks"], raw_event=kind)
        if kind == "planned":
            require(identifier not in seen and not paired and attempt is None, "Invalid PC fragment plan")
            seen.add(identifier)
            plans[identifier] = segment, row["packet_sha256"]
        elif kind in {"admitted", "duplicate", "queue_full"}:
            require(identifier in plans and plans[identifier][0] == segment and not paired and attempt is None,
                    "PC fragment decision lacks its matching plan")
            plan = plans.pop(identifier)
            if kind == "admitted":
                pending[identifier] = plan
                events.append(dict(event, event="admitted", amount=1))
            else:
                declined.append(event)
        else:
            require(all(key in pending and pending[key][0] == segment for key in related),
                    "PC text event lacks matching pending fragments")
            if kind == "eligible":
                require(attempt is None and tuple(list(pending)[:len(related)]) == related,
                        "Overlapping or out-of-order PC text send attempt")
                require(paired or pending[identifier][1] == row["packet_sha256"],
                        "Single-fragment packet differs from its plan")
                attempt = related, segment, row["packet_sha256"]
            elif kind == "datagram":
                require(attempt == (related, segment, row["packet_sha256"]) and datagram is None
                        and type(row["sent"]) is int and row["sent"] in {0, 1}
                        and type(row["bytes"]) is int and row["bytes"] > 0
                        and type(row["send_id"]) is int and row["send_id"] == send_id + 1,
                        "PC datagram differs from its eligible attempt")
                datagram = row["sent"]
                send_id += 1
            elif kind in {"completed", "retry_pending"}:
                require(attempt is not None and attempt[:2] == (related, segment)
                        and (datagram == 1 if kind == "completed" else datagram != 1),
                        "PC text outcome disagrees with its datagram")
                attempt = datagram = None
                if kind == "completed":
                    for key in related:
                        pending.pop(key)
                        events.append(dict(event, id=str(key), event="completed"))
            else:
                require(kind in TEXT_REMOVAL and not paired and attempt is None and identifier == next(iter(pending)),
                        "Invalid PC text discard event")
                pending.pop(identifier)
                events.append(dict(event, event=TEXT_REMOVAL[kind]))
    require(not plans and attempt is None, "Incomplete PC fragment plan or send attempt")
    return events, declined, sorted(pending)


def request_lifecycle(rows, capture_ok):
    sent, accepted, terminals, disconnected = set(), set(), {}, set()
    errors = []
    legacy_writes = 0
    for row in rows:
        event = row["event"]
        identity = row["connection"], row["segment"]
        if event == "legacy_sent":
            legacy_writes += 1
        elif event == "sent":
            sent.add(identity)
        elif event == "accepted" or event in REQUEST_TERMINALS:
            # The timeout path leaves the ID in flight until disconnect cleans it up.
            if event == "disconnected_inflight" and terminals.get(identity) == "timeout" and identity not in disconnected:
                disconnected.add(identity)
                continue
            if identity not in sent or identity in terminals or (event == "accepted" and identity in accepted):
                errors.append(dict(connection=identity[0], segment=identity[1], event=event))
            elif event == "accepted":
                accepted.add(identity)
            else:
                terminals[identity] = event
    missing = sorted(sent - terminals.keys())
    return dict(scope="PC-observed negotiated request outcomes", requests_sent=len(sent), accepted=len(accepted),
                outcomes=dict(sorted(Counter(terminals.values()).items())), legacy_writes=legacy_writes,
                missing=[dict(connection=connection, segment=segment) for connection, segment in missing],
                unexpected=errors, complete=bool(capture_ok and sent and not (missing or errors or legacy_writes)))


def reconcile(rows):
    require(len(rows) >= 2, "Missing PC audit header or trailer")
    header, footer = rows[0], rows[-1]
    frequency = header.get("qpc_frequency_hz")
    digesting = header.get("content_hashes")
    require(header.get("type") == "header" and header.get("schema_version") == 3
            and type(digesting) is int and digesting in {0, 1}
            and type(frequency) is int and frequency > 0, "Unsupported PC queue audit header")
    require(footer.get("type") == "end" and type(footer.get("capture_ok")) is int
            and footer["capture_ok"] in {0, 1}, "Missing closed PC audit")
    audio, text = [], []
    for row in rows[1:-1]:
        kind = row["type"]
        if kind in {"audio_flow", "fragment", "datagram"}:
            require(type(row.get("qpc_ticks")) is int and row["qpc_ticks"] > 0, "Invalid PC queue clock")
            (audio if kind == "audio_flow" else text).append(row)
        else:
            require(kind in {"packet", "vad_window", "stage", "audio_plan", "stable_text", "replay_progress",
                             "replay_resource", "replay_source", "replay_vad_window", "replay_audio_plan"},
                    "Unknown or repeated PC audit boundary")
    for group in (audio, text):
        require(all(left["qpc_ticks"] <= right["qpc_ticks"] for left, right in zip(group, group[1:])),
                "PC queue clock regressed inside its source")
    audio_events, audio_declined = audio_lifecycle(audio)
    text_events, text_declined, pending_text = text_lifecycle(text, bool(digesting))
    events = sorted(audio_events + text_events, key=lambda row: row["qpc_ticks"])
    occupancy = dict(pc_audio_samples=0, pc_text_fragments=0)
    peaks = occupancy.copy()
    amounts = {}
    for event in events:
        event["ns"] = event["qpc_ticks"] * 1_000_000_000 // frequency
        queue, identifier = event["queue"], event["id"]
        if event["event"] == "admitted":
            amounts[queue, identifier] = event["amount"]
            occupancy[queue] += event["amount"]
            peaks[queue] = max(peaks[queue], occupancy[queue])
        else:
            occupancy[queue] -= amounts.pop((queue, identifier))
    return dict(scope="PC pending queues only", clock="windows_qpc_ns", qpc_frequency_hz=frequency,
                input=header.get("input"), capture_ok=bool(footer["capture_ok"]), queue_events=events,
                request_lifecycle=request_lifecycle(audio, footer["capture_ok"]),
                peak_pending=peaks, accounted_pending_at_close=occupancy,
                declined_audio=audio_declined, declined_text=text_declined, pending_text_at_close=pending_text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--require-request-terminals", action="store_true",
                        help="Return failure if negotiated requests do not all have one observed outcome")
    args = parser.parse_args()
    raw = args.audit.read_bytes()
    report = reconcile([json.loads(line) for line in raw.splitlines()])
    report["source_sha256"] = sha256(raw).hexdigest()
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    if args.require_request_terminals and not report["request_lifecycle"]["complete"]:
        raise SystemExit("PC request-outcome audit is incomplete")


if __name__ == "__main__":
    main()
