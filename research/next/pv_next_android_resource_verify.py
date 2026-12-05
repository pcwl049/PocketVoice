"""Recompute ordinary Android memory and foreground snapshots from a closed capture."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from pv_next_android_resources import SERIAL, memory_sample, service_snapshot
from pv_next_eval import parse_jsonl, require, valid_hash


def verify(rows):
    require(len(rows) >= 5, "Android resource capture is incomplete")
    header, *body, footer = rows
    require(header["type"] == "header" and header["clock"] == "windows_qpc_ns"
            and header["endpoint"] == SERIAL and valid_hash(header["installed_apk_sha256"])
            and header["foreground_bookends"] is True and header.get("foreground_each_sample") is True,
            "Expected a per-sample ordinary Android foreground capture")
    pid, uid, start = (header[key] for key in ("pid", "uid", "process_start_ticks"))
    require(all(type(value) is int and value > 0 for value in (pid, uid, start)),
            "Missing Android process identity")
    boot_id = str(UUID(header["boot_id"]))
    require(footer["type"] == "end" and type(footer["samples"]) is int and footer["samples"] > 0
            and len(body) == 2 + 2 * footer["samples"], "Missing closure or paired foreground snapshots")

    last = 0

    def bracket(row):
        nonlocal last
        before, after = row["pc_before_ns"], row["pc_after_ns"]
        require(type(before) is int and type(after) is int and 0 < before < after and last <= before,
                "Android resource observation brackets are out of order")
        last = after
        return [before, after]

    def foreground(row, phase, sequence=None):
        require(row["type"] == "fgs_snapshot" and row["phase"] == phase
                and row.get("sample_sequence") == sequence, "Unexpected foreground snapshot order")
        window = bracket(row)
        require(service_snapshot(row["service_dump"], pid, uid) == row["snapshot"],
                "Normalized foreground snapshot differs from its raw service record")
        return window

    opening = foreground(body[0], "opening")
    samples = []
    for sequence, (memory, service) in enumerate(zip(body[1:-1:2], body[2:-1:2], strict=True), start=1):
        require(memory["type"] == "memory" and memory["sample_sequence"] == sequence,
                "Unexpected Android memory sample order")
        memory_window = bracket(memory)
        metrics = memory_sample(memory["raw"], pid, start)
        require(metrics["uid"] == uid and all(memory[key] == value for key, value in metrics.items()),
                "Normalized Android memory differs from its raw process record")
        require(not samples or samples[-1]["android_peak_rss_bytes"] <= metrics["android_peak_rss_bytes"],
                "Android process memory high-water mark decreased")
        service_window = foreground(service, "periodic", sequence)
        samples.append(dict(sequence=sequence, memory_qpc_ns=memory_window, foreground_qpc_ns=service_window,
                            android_peak_rss_bytes=metrics["android_peak_rss_bytes"],
                            android_pss_bytes=metrics["android_pss_bytes"]))
    closing = foreground(body[-1], "closing")
    require(type(footer["observed_ns"]) is int and footer["observed_ns"] >= last,
            "Android resource capture closed before its last observation")
    return dict(scope="Android process memory and point foreground observations", clock=header["clock"],
                endpoint=SERIAL, installed_apk_sha256=header["installed_apk_sha256"], boot_id=boot_id,
                pid=pid, uid=uid, process_start_ticks=start, foreground_opening_qpc_ns=opening,
                foreground_closing_qpc_ns=closing, capture_closed_qpc_ns=footer["observed_ns"], samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raw = args.capture.read_bytes()
    rows = list(parse_jsonl(raw.decode("utf-8-sig").splitlines(), args.capture.name))
    report = verify(rows)
    report["source_sha256"] = sha256(raw).hexdigest()
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
