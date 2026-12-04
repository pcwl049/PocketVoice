"""Summarize PV_START markers from one boot's process-scoped logcat capture."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import UUID

from pv_next_eval import require


LINE = re.compile(
    r"^\S+\s+\S+\s+(\d+)\s+(\d+)\s+I\s+PocketVoiceService\s*:\s*(PV_START\b.*)$"
)
MARKER = re.compile(r"PV_START run_boottime_ns=(\d+) phase=([a-z_]+) elapsed_ns=(\d+)")
TERMINAL = {
    "ready", "native_unavailable", "prepare_failed", "prepared_cancelled",
    "native_start_failed", "not_ready", "stop_requested",
}
INTERVALS = {
    "foreground_promotion": ("foreground_requested", "foreground_promoted"),
    "prepare_dispatch": ("prepare_queued", "prepare_entered"),
    "model_access": ("model_access_requested", "model_access_acquired"),
    "model_files": ("model_files_preparing", "model_files_ready"),
    "runtime_preparation": ("runtime_preparing", "runtime_ready"),
    "native_init": ("native_init_requested", "native_init_complete"),
    "prepared_callback_dispatch": ("prepare_complete", "prepared_callback"),
    "native_start_call": ("native_start_requested", "native_start_returned"),
}
PHASES = TERMINAL | {"model_resolved", "prepare_exception"} | {
    phase for endpoints in INTERVALS.values() for phase in endpoints
}


def summarize(lines, pid, boot_id):
    require(pid > 0, "Expected a positive Android PID")
    boot_id = str(UUID(boot_id))
    attempts = {}
    for line_number, line in enumerate(lines, start=1):
        entry = LINE.fullmatch(line)
        if entry is None or int(entry[1]) != pid:
            continue
        marker = MARKER.fullmatch(entry[3])
        require(marker is not None, f"Malformed startup marker on line {line_number}")
        run, phase, elapsed = int(marker[1]), marker[2], int(marker[3])
        require(run > 0 and phase in PHASES, f"Unknown startup run or phase on line {line_number}")
        rows = attempts.setdefault(run, {})
        require(phase not in rows, f"Repeated startup phase {phase} in run {run}")
        rows[phase] = dict(phase=phase, elapsed_ns=elapsed, tid=int(entry[2]), source_line=line_number)

    reports = []
    for run, phases in sorted(attempts.items()):
        events = sorted(phases.values(), key=lambda row: (row["elapsed_ns"], row["source_line"]))
        terminals = TERMINAL.intersection(phases)
        require(len(terminals) <= 1, f"Multiple startup terminal phases in run {run}")
        terminal = phases[next(iter(terminals))] if terminals else None
        intervals = {}
        for name, (start, end) in INTERVALS.items():
            if start in phases and end in phases:
                duration = phases[end]["elapsed_ns"] - phases[start]["elapsed_ns"]
                require(duration >= 0, f"Startup interval {name} regressed in run {run}")
                intervals[name] = duration
        reports.append(dict(
            run_boottime_ns=run, opening_observed="foreground_requested" in phases,
            terminal_phase=terminal["phase"] if terminal else None,
            terminal_elapsed_ns=terminal["elapsed_ns"] if terminal else None,
            last_observed_phase=events[-1]["phase"],
            last_observed_elapsed_ns=events[-1]["elapsed_ns"],
            intervals_ns=intervals, events=events,
        ))
    return dict(
        scope="startup_markers_only", clock="android_boottime_ns", pid=pid,
        capture_boot_id=boot_id, attempts=reports,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--boot-id", required=True, help="Boot ID verified by the log collector")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raw = args.log.read_bytes()
    try:
        report = summarize(raw.decode("utf-8", errors="replace").splitlines(), args.pid, args.boot_id)
    except ValueError as error:
        parser.error(str(error))
    report["source_sha256"] = sha256(raw).hexdigest()
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
