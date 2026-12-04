"""Collect bounded Windows QPC / Android steady-clock observations over EasyTier ADB."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
from queue import Queue
import subprocess
from threading import Thread
import time
from uuid import uuid4

from pv_next_eval import require


SERIAL = "10.144.0.2:5555"


def clock_sample(request, line, pc_before, pc_after):
    echoed, mono_before, steady, mono_after, boot, boot_after = map(int, line.split())
    require(echoed == request and 0 <= mono_before <= steady <= mono_after <= boot
            and mono_after <= boot_after and 0 <= pc_before < pc_after,
            "Invalid bracket or response from the Android probe")
    return dict(request=request, pc_before_ns=pc_before, pc_after_ns=pc_after, android_before_ns=mono_before,
                android_steady_ns=steady, android_after_ns=mono_after, android_boottime_ns=boot,
                android_monotonic_after_boottime_ns=boot_after,
                android_boottime_minus_monotonic_lower_ns=max(0, boot - boot_after),
                android_boottime_minus_monotonic_upper_ns=boot - mono_after,
                pc_minus_android_lower_ns=pc_before - steady, pc_minus_android_upper_ns=pc_after - steady)


def collect(adb, probe):
    command = [adb, "-s", SERIAL]

    def run(*args):
        return subprocess.run([*command, *args], check=True, capture_output=True, text=True, timeout=25).stdout.strip()

    pc_clock = time.get_clock_info("perf_counter").implementation
    require("QueryPerformanceCounter" in pc_clock, "Run on the Windows PC that produces the acceptance timestamps")
    require(run("shell", "getprop", "ro.product.device") == "onyx"
            and run("shell", "uname", "-m") == "aarch64", "Expected the physical onyx over EasyTier")
    boot_id = run("shell", "cat", "/proc/sys/kernel/random/boot_id")
    require(bool(boot_id), "Android boot identity is missing")
    remote = "/data/local/tmp/pv-clock-" + uuid4().hex
    run("shell", "test", "!", "-e", remote)
    with probe.open("rb") as stream:
        probe_hash = file_digest(stream, "sha256").hexdigest()

    batches = []
    try:
        run("push", str(probe), remote)
        require(run("shell", "sha256sum", remote).split()[0] == probe_hash, "Remote clock probe changed")
        run("shell", "chmod", "700", remote)
        with subprocess.Popen([*command, "shell", "-T", remote], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, encoding="ascii") as process:
            replies = Queue()

            def receive():
                for line in process.stdout:
                    replies.put(line)
                replies.put("")

            thread = Thread(target=receive, daemon=True)
            thread.start()
            try:
                request = 0
                for _ in range(2):
                    batch = []
                    for _ in range(24):
                        request += 1
                        before = time.perf_counter_ns()
                        process.stdin.write(f"{request}\n")
                        process.stdin.flush()
                        line = replies.get(timeout=5)
                        after = time.perf_counter_ns()
                        require(bool(line), "Android clock probe exited before replying")
                        batch.append(clock_sample(request, line, before, after))
                    batches.append(batch)
                    if len(batches) == 1:
                        time.sleep(15)
                process.stdin.close()
                require(process.wait(timeout=5) == 0, "Android clock probe did not exit cleanly")
                thread.join(timeout=5)
                require(not thread.is_alive() and not replies.get(timeout=1), "Unexpected extra clock probe response")
            finally:
                if process.poll() is None:
                    process.kill()
    finally:
        run("shell", "rm", "-f", remote)
        run("shell", "test", "!", "-e", remote)
    require(run("shell", "cat", "/proc/sys/kernel/random/boot_id") == boot_id, "Android rebooted during clock collection")
    tightest = [min(batch, key=lambda row: row["pc_after_ns"] - row["pc_before_ns"]) for batch in batches]
    return dict(scope="instantaneous causality brackets; no continuous clock mapping",
                endpoint=SERIAL, device="onyx", boot_id=boot_id, probe_sha256=probe_hash,
                pc_clock=pc_clock, android_clock="libc++ steady_clock bracketed by CLOCK_MONOTONIC",
                temporary_probe_removed=True, narrowest_sample_by_batch=tightest, batches=batches)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    require(not args.out.exists(), "Output already exists")
    report = collect(args.adb, args.probe)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
