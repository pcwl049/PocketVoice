"""Read ordinary PocketVoice process memory and foreground-service snapshots."""

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import shlex
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from verify_ordinary_readiness import PACKAGE, adb_shell, inspect_device

from pv_next_eval import require, valid_hash


SERIAL = "10.144.0.2:5555"
COMPONENT = PACKAGE + "/.SttForegroundService"
STAT = re.compile(r"^(\d+) \(.*\) ([A-Za-z](?: \S+)+)$")


def one(pattern, text):
    matches = re.findall(pattern, text, re.MULTILINE)
    require(len(matches) == 1, "Missing or ambiguous Android resource field")
    return matches[0]


def process_identity(stat):
    record = STAT.fullmatch(stat.strip())
    require(record is not None, "Invalid Linux process stat record")
    fields = record[2].split()
    require(len(fields) >= 20 and fields[19].isdigit() and int(fields[19]) > 0, "Missing process start ticks")
    return int(record[1]), int(fields[19])


def memory_sample(raw, pid, start_ticks=None):
    sections = re.split(r"^__PV_(STAT|STATUS|PSS|END)__$", raw.strip(), flags=re.MULTILINE)
    require(sections[0] == "" and sections[1::2] == ["STAT", "STATUS", "PSS", "END"],
            "Unexpected Android memory record layout")
    first, status, pss, last = (part.strip() for part in sections[2::2])
    identity = process_identity(first)
    require(identity == process_identity(last) and identity[0] == pid
            and (start_ticks is None or identity[1] == start_ticks), "Android process changed during memory read")
    uid = int(one(r"^Uid:[ \t]+(\d+)[ \t]+\d+[ \t]+\d+[ \t]+\d+$", status))
    rss = int(one(r"^VmHWM:[ \t]+(\d+)[ \t]+kB$", status))
    proportional = int(one(r"^Pss:[ \t]+(\d+)[ \t]+kB$", pss))
    require(uid > 0 and rss > 0 and proportional > 0, "Missing live Android memory counters")
    return dict(pid=pid, uid=uid, process_start_ticks=identity[1], android_peak_rss_bytes=rss * 1024,
                android_pss_bytes=proportional * 1024)


def service_snapshot(raw, pid, uid=None):
    text = "\n".join(raw.splitlines())
    marker = re.search(r"^[ \t]*User 0 active services:[ \t]*$", text, re.MULTILINE)
    require(marker is not None, "Missing user-0 active services section")
    active = re.split(r"\n(?:[^ \t\n]|[ \t]*User \d+ |[ \t]*Connection bindings:)",
                      text[marker.end():], maxsplit=1)[0]
    blocks = re.split(r"^[ \t]*\* ServiceRecord\{", active, flags=re.MULTILINE)[1:]
    component = re.escape(COMPONENT)
    matches = [block for block in blocks if re.match(rf"\S+ u0 {component}(?:\s|\}})", block)]
    require(len(matches) == 1, "Expected exactly one ordinary user-0 service record")
    service = matches[0]
    for field in ("packageName", "processName"):
        require(one(rf"^\s*{field}=(\S+)\s*$", service) == PACKAGE, "Unexpected foreground service package")
    process, app = one(rf"^\s*app=ProcessRecord\{{\S+ (\d+):{re.escape(PACKAGE)}/u0a(\d+)\}}\s*$", service)
    service_uid = 10000 + int(app)
    require(int(process) == pid and (uid is None or service_uid == uid),
            "Foreground service belongs to another process")
    state, notification = one(r"^\s*isForeground=(true|false) foregroundId=(\d+)(?=\s|$)", service)
    require(state == "true" and int(notification) == 27000, "Ordinary recognition service is not foreground")
    return dict(pid=pid, uid=service_uid, component=COMPONENT, foreground_id=int(notification),
                android_foreground_service=True, raw_sha256=sha256(raw.encode("utf-8")).hexdigest())


def replay_closed(audit, binding):
    """A flushed, matching replay footer is the signal to take a final Android sample."""
    try:
        stream = audit.open("rb")
    except (FileNotFoundError, PermissionError):
        # The replay may not have started, or the live Windows writer may own the file.
        return False
    with stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 512))
        tail = stream.read()
        if not tail.endswith(b"\n") or b'"type":"end"' not in tail.splitlines()[-1].replace(b" ", b""):
            return False
        stream.seek(0)
        rows = [json.loads(line) for line in stream]
    require(rows[-1] == {"type": "end", "capture_ok": 1}, "PC replay did not close successfully")
    require(rows[0].get("input") == "realtime_wav" and rows[0].get("content_hashes") == 1,
            "Expected the hashed PC replay audit")
    total = binding["planned_samples"]
    sources = [row for row in rows if row["type"] == "replay_source"]
    require(sources == [dict(type="replay_source", samples=total, wav_sha256=binding["inputs"]["wav"]["sha256"])],
            "PC replay source does not match the bound WAV")
    progress = [row["samples"] for row in rows if row["type"] == "replay_progress"]
    resource_phases = [row["phase"] for row in rows if row["type"] == "replay_resource"]
    require(len(progress) >= 2 and progress[0] == 0 and progress[-1] == total
            and resource_phases == ["opening", "closing"] and sum(row["type"] == "end" for row in rows) == 1,
            "PC replay lacks the complete sample span or post-drain observation")
    return True


def collect(shell, pid, apk, count, interval, observe_fgs, output, *, fgs_each_sample=False,
            capture_ready=None, playback_closed=None):
    require(0 < pid < 2**31 and valid_hash(apk) and count > 0 and math.isfinite(interval) and interval > 0,
            "Expected a PID, exact signed APK digest and positive sampling cadence")
    require("QueryPerformanceCounter" in time.get_clock_info("perf_counter").implementation,
            "Run on the Windows observation host")
    require((capture_ready is None) == (playback_closed is None)
            and (playback_closed is None or (fgs_each_sample and count >= 2)),
            "Coordinated replay needs first and final paired Android samples")
    require(inspect_device(shell, apk, None, "onyx")["status"] == "candidate_installed",
            "Exact ordinary onyx APK is not installed")
    boot = shell("cat", "/proc/sys/kernel/random/boot_id")
    require(re.fullmatch(r"[a-f0-9-]{36}", boot), "Android boot identity is missing")
    path = f"/proc/{pid}"
    remote = (f"set -e; echo __PV_STAT__; cat {path}/stat; echo __PV_STATUS__; "
              f"grep -E '^(Uid|VmHWM):' {path}/status; echo __PV_PSS__; grep '^Pss:' {path}/smaps_rollup; "
              f"echo __PV_END__; cat {path}/stat")
    peak = 0

    def write(row):
        output.write(json.dumps(row) + "\n")
        output.flush()

    def same_identity():
        require(shell("pidof", PACKAGE) == str(pid)
                and shell("cat", "/proc/sys/kernel/random/boot_id") == boot,
                "Ordinary Android process or boot changed")

    def read_identity():
        command = f"set -e; cat {path}/stat; grep '^Uid:' {path}/status"
        raw = shell("su -c " + shlex.quote(command))
        stat, uid_line = raw.splitlines()
        return (*process_identity(stat), int(one(r"^Uid:[ \t]+(\d+)\b", uid_line)))

    def sample_service(phase, sequence=None):
        same_identity()
        require(read_identity() == (pid, start, uid), "Android process changed before foreground observation")
        before = time.perf_counter_ns()
        raw = shell("dumpsys", "activity", "services", PACKAGE)
        after = time.perf_counter_ns()
        same_identity()
        require(read_identity() == (pid, start, uid), "Android process changed during foreground observation")
        row = dict(type="fgs_snapshot", phase=phase, pc_before_ns=before, pc_after_ns=after,
                   snapshot=service_snapshot(raw, pid, uid), service_dump=raw)
        if sequence is not None:
            row["sample_sequence"] = sequence
        write(row)

    same_identity()
    observed_pid, start, uid = read_identity()
    require(observed_pid == pid, "Initial Android process stat does not match the selected PID")
    bookends = observe_fgs or fgs_each_sample
    header = dict(type="header", clock="windows_qpc_ns", endpoint=SERIAL, installed_apk_sha256=apk,
                  boot_id=boot, pid=pid, uid=uid, process_start_ticks=start, foreground_bookends=bookends)
    if fgs_each_sample:
        header["foreground_each_sample"] = True
    write(header)
    if bookends:
        sample_service("opening")
    due = time.perf_counter()
    for sequence in range(1, count + 1):
        delay = due - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        finishing = sequence > 1 and playback_closed is not None and playback_closed()
        same_identity()
        before = time.perf_counter_ns()
        raw = shell("su -c " + shlex.quote(remote))
        after = time.perf_counter_ns()
        same_identity()
        sample = memory_sample(raw, pid, start)
        require(uid == sample["uid"] and sample["android_peak_rss_bytes"] >= peak,
                "Android process UID or RSS high-water mark changed")
        peak = sample["android_peak_rss_bytes"]
        row = dict(type="memory", pc_before_ns=before, pc_after_ns=after, raw=raw, **sample)
        if fgs_each_sample:
            row["sample_sequence"] = sequence
        write(row)
        if fgs_each_sample:
            sample_service("periodic", sequence)
        if sequence == 1 and capture_ready is not None:
            capture_ready()
        if finishing:
            break
        due += interval
        now = time.perf_counter()
        if due <= now:
            due = now + interval
    else:
        require(playback_closed is None, "PC replay did not close within the Android sample budget")
    if bookends:
        sample_service("closing")
    require(inspect_device(shell, apk, None, "onyx")["status"] == "candidate_installed",
            "Ordinary APK changed during the resource observation")
    same_identity()
    require(read_identity() == (pid, start, uid), "Android process changed before resource observation closed")
    write(dict(type="end", samples=sequence, observed_ns=time.perf_counter_ns()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--apk-sha256", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--samples", type=int, required=True)
    parser.add_argument("--interval", type=float, default=15)
    foreground = parser.add_mutually_exclusive_group()
    foreground.add_argument("--fgs-bookends", action="store_true")
    foreground.add_argument("--fgs-each-sample", action="store_true",
                            help="Collect a verified foreground-service snapshot for every sample and at both bookends")
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--replay-audit", type=Path, help="New PC timing JSONL path for this run")
    parser.add_argument("--replay-binding", type=Path, help="Frozen PC/APK/WAV binding for the run")
    parser.add_argument("--ready-file", type=Path, help="Create this signal after the first verified sample pair")
    args = parser.parse_args()
    paths = (args.replay_audit, args.replay_binding, args.ready_file)
    ready = finished = None
    if any(path is not None for path in paths):
        require(all(path is not None for path in paths) and args.fgs_each_sample,
                "Pass all replay coordination paths with --fgs-each-sample")
        require(len({path.resolve() for path in (*paths, args.out)}) == 4
                and not args.replay_audit.exists() and not args.ready_file.exists(),
                "Expected distinct, fresh PC replay audit and Android ready paths")
        binding = json.loads(args.replay_binding.read_bytes())
        require(valid_hash(binding["inputs"]["wav"]["sha256"])
                and type(binding["planned_samples"]) is int and binding["planned_samples"] > 0
                and binding["artifacts"]["candidate_apk"]["sha256"] == args.apk_sha256,
                "Replay binding must name the exact APK and a nonempty WAV")

        def ready():
            require(not args.replay_audit.exists(), "PC replay opened before the first Android sample")
            with args.ready_file.open("x", encoding="utf-8") as signal:
                signal.write("Android memory and foreground sampled\n")

        def finished():
            return replay_closed(args.replay_audit, binding)

    with args.out.open("x", encoding="utf-8") as file:
        collect(adb_shell(args.adb, SERIAL), args.pid, args.apk_sha256,
                args.samples, args.interval, args.fgs_bookends, file, fgs_each_sample=args.fgs_each_sample,
                capture_ready=ready, playback_closed=finished)


if __name__ == "__main__":
    main()
