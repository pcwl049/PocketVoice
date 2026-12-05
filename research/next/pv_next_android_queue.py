"""Reconcile one Android queue run from raw logcat threadtime records."""

import argparse
from collections import deque
from hashlib import sha256
import json
from pathlib import Path
import re

from pv_next_eval import require


LINE = re.compile(r"^\S+\s+\S+\s+(\d+)\s+\d+\s+I\s+STT_Native\s*:\s*(PV_QUEUE.*)$")
RUN = re.compile(r"^PV_QUEUE(?:_BEGIN|_END)? run_us=(\d+)\b")
BEGIN = re.compile(r"PV_QUEUE_BEGIN run_us=\d+ capacity=(\d+)")
END = re.compile(r"PV_QUEUE_END run_us=\d+ events=(\d+) pending=(\d+)")
EVENT = re.compile(
    r"PV_QUEUE run_us=\d+ seq=(\d+) job=(\d+) connection=(\d+) segment=(\d+) final=([01]) "
    r"event=(enqueued|dequeued|inactive|cleared|cancelled|rejected) pending=(\d+) mono_ns=(\d+)"
)


def reconcile(lines, pid, run, *, allow_open_prefix=False):
    require(pid > 0 and run > 0, "Expected a positive PID and Android run")
    capacity = footer = None
    rows = {}
    for line in lines:
        match = LINE.fullmatch(line)
        if match is None or int(match[1]) != pid:
            continue
        message = match[2]
        identifier = RUN.match(message)
        require(identifier is not None, "Malformed Android queue run identity")
        if int(identifier[1]) != run:
            continue
        begin, end, event = (pattern.fullmatch(message) for pattern in (BEGIN, END, EVENT))
        require(footer is None, "Android queue record follows its closing marker")
        if begin:
            require(capacity is None and int(begin[1]) > 0, "Invalid or repeated Android queue opening")
            capacity = int(begin[1])
            continue
        require(capacity is not None, "Android queue opening is missing")
        if end:
            footer = tuple(map(int, end.groups()))
            continue
        require(event is not None, "Malformed Android queue event")
        sequence = int(event[1])
        require(sequence > 0 and sequence not in rows, "Invalid or repeated Android queue sequence")
        rows[sequence] = event.groups()[1:]

    require(capacity is not None, "Android queue opening is missing")
    if not allow_open_prefix or footer is not None:
        require(footer == (len(rows), 0), "Missing or incomplete Android queue closing marker")
    ordered = sorted(rows)
    require(all(sequence == index for index, sequence in enumerate(ordered, start=1)),
            "Gap in Android queue sequence")

    pending, events, rejected = deque(), [], []
    last_ns, last_job, peak = run * 1000, 0, 0
    cancelling = False
    for sequence in ordered:
        job, connection, segment, final, kind, depth, ns = rows[sequence]
        job, depth, ns = int(job), int(depth), int(ns)
        require(ns >= last_ns, "Android queue clock regressed")
        last_ns = ns
        identity = (job, int(connection), int(segment), final == "1")
        row = dict(ns=ns, queue="android_audio_jobs", id=f"{pid}:{run}:{job}",
                   sequence=sequence, connection=identity[1], segment=identity[2], final=identity[3],
                   raw_event=kind, pending=depth)
        require(not cancelling or kind in {"cancelled", "rejected"},
                "Android queue changed after cancellation")
        cancelling = cancelling or kind == "cancelled"
        if kind in {"enqueued", "rejected"}:
            require(job == last_job + 1, "Android queue job sequence is inconsistent")
            last_job = job
            if kind == "enqueued":
                pending.append(identity)
                events.append(dict(row, event="admitted", amount=1))
            else:
                rejected.append(row)
        else:
            require(identity in pending, "Android queue removal has no matching admission")
            if kind != "inactive":
                require(identity == pending[0], "Android queue removed a job out of order")
            pending.remove(identity)
            events.append(dict(row, event="completed" if kind == "dequeued" else "cancelled"))
        require(depth == len(pending) <= capacity, "Android queue reported inconsistent pending depth")
        peak = max(peak, depth)
    report = dict(clock="android_steady_monotonic_ns", scope="android_pending_queue_only",
                  pid=pid, run_us=run, capacity=capacity, observed_events=len(rows), peak_pending=peak,
                  queue_events=events, rejected_attempts=rejected)
    if footer is not None:
        require(not pending, "Android queue still has pending jobs at close")
        report["final_pending"] = 0
    else:
        report.update(scope="android_observed_queue_prefix", observed_pending=len(pending), closed=False)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--run-us", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--allow-open-prefix", action="store_true",
                        help="Verify consecutive observed events even if the native closing marker is missing")
    args = parser.parse_args()
    raw = args.log.read_bytes()
    report = reconcile(raw.decode("utf-8", errors="replace").splitlines(), args.pid, args.run_us,
                       allow_open_prefix=args.allow_open_prefix)
    report["source_sha256"] = sha256(raw).hexdigest()
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
