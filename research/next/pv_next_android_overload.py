"""Reconcile a single-client Android audio burst against the closed native queue."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from pv_next_android_queue import reconcile as android_queue
from pv_next_eval import require, valid_hash

METHOD = "android-peer-burst-v1"


def reconcile(peer, queue, connection):
    require(type(connection) is int and connection > 0, "Missing Android overload connection")
    require(bool(peer) and all(isinstance(row, dict) for row in peer), "Missing or invalid peer overload capture")
    capacity, *events = peer
    require(capacity.get("kind") == "capacity" and capacity.get("segment") == 0
            and type(capacity.get("samples")) is int and capacity["samples"] > 0,
            "Missing negotiated audio capacity")
    clocks = [event.get("clock_ns") for event in peer]
    require(all(type(clock) is int and clock >= 0 for clock in clocks)
            and clocks == sorted(clocks), "Invalid peer clock order")

    offered, accepted, terminals = {}, set(), {}
    for index, event in enumerate(events):
        segment, kind = event.get("segment"), event.get("kind")
        require(type(segment) is int and 0 < segment < (1 << 32), "Invalid peer segment ID")
        if kind == "offered":
            samples, digest = event.get("samples"), event.get("pcm_sha256")
            require(segment not in offered and type(samples) is int and 0 < samples <= capacity["samples"]
                    and valid_hash(digest), "Duplicate or invalid offered audio")
            offered[segment] = index, samples, digest
            continue
        require(segment in offered and segment not in terminals, "Unexpected or repeated peer reply")
        if kind == "accepted":
            require(segment not in accepted, "Duplicate Accepted")
            accepted.add(segment)
            continue
        require((kind == "busy" and segment not in accepted)
                or (kind in ("text", "no_text") and segment in accepted),
                "Terminal does not match Accepted state")
        require(valid_hash(event.get("body_sha256")) if kind == "text" else event.get("body_sha256") is None,
                "Invalid peer terminal payload receipt")
        terminals[segment] = kind, index

    require(len(offered) >= 3 and offered.keys() == terminals.keys(), "Incomplete burst and recovery terminals")
    *burst, recovery = offered
    require(len({identity[1:] for identity in offered.values()}) == 1, "Burst and recovery used different PCM")
    first_reply = next(index for index, row in enumerate(events) if row["kind"] != "offered")
    require(offered[burst[-1]][0] < first_reply
            and all(terminals[segment][1] < offered[recovery][0] for segment in burst),
            "Expected an unpaced burst followed by a separate recovery request")
    busy = {segment for segment, terminal in terminals.items() if terminal[0] == "busy"}
    burst_busy = sorted(busy.intersection(burst))
    require(burst_busy and any(terminals[segment][0] == "text" for segment in burst),
            "Burst did not show both Busy and successful recognition")

    native = queue["queue_events"] + queue["rejected_attempts"]
    burst_native = [row for row in native if row["connection"] == connection]
    require(len(burst) > queue["capacity"]
            and all(row["segment"] in offered and row["final"] for row in burst_native),
            "Expected an isolated burst exceeding the native waiting capacity")
    for segment in offered:
        rows = [row for row in burst_native if row["segment"] == segment]
        expected = ["rejected"] if segment in busy else ["enqueued", "dequeued"]
        require([row["raw_event"] for row in rows] == expected
                and len({row["id"] for row in rows}) == 1,
                "Android queue events disagree with the peer terminal")
        if segment in busy:
            require(rows[0]["pending"] == queue["capacity"], "Busy did not coincide with a full native queue")
    first_admission = min(row["sequence"] for row in burst_native if row["raw_event"] == "enqueued")
    burst_end = max(row["sequence"] for row in burst_native if row["segment"] in burst)
    require(all(first_admission < row["sequence"] for row in burst_native if row["segment"] in burst_busy)
            and all(burst_end < row["sequence"] for row in burst_native if row["segment"] == recovery),
            "Android queue does not bracket Busy and recovery within the burst")
    recovery_kind, recovery_index = terminals[recovery]
    return dict(queue="android_audio_jobs", capacity_units=queue["capacity"], offered_units=len(burst),
                rejected_units=len(burst_busy), deferred_units=0, recovered=recovery_kind == "text",
                android_pending_at_close=queue["final_pending"], connection=connection,
                android_pid=queue["pid"], android_run_us=queue["run_us"], burst_segments=burst, busy_segments=burst_busy,
                android_rejected_ns=[row["ns"] for row in burst_native if row["segment"] in busy],
                recovery_segment=recovery, recovery_terminal=recovery_kind,
                recovery_text_sha256=events[recovery_index].get("body_sha256"),
                pcm_samples=offered[recovery][1], pcm_sha256=offered[recovery][2],
                negotiated_audio_capacity_samples=capacity["samples"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peer", type=Path, required=True)
    parser.add_argument("--android-log", type=Path, required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--run-us", type=int, required=True)
    parser.add_argument("--connection", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    peer, android = args.peer.read_bytes(), args.android_log.read_bytes()
    queue = android_queue(android.decode("utf-8-sig").splitlines(), args.pid, args.run_us)
    result = reconcile([json.loads(line) for line in peer.splitlines()], queue, args.connection)
    result.update(peer_sha256=sha256(peer).hexdigest(), android_log_sha256=sha256(android).hexdigest())
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
