"""Collect bounded Windows QPC / Android steady-clock observations over EasyTier ADB."""

import argparse
from hashlib import file_digest
import json
import math
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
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


def sample_batches(stream, replies, count, samples, interval, progress=None, finished=None):
    batches = []
    request = 0
    deadline = time.perf_counter()
    for index in range(count):
        remaining = deadline - time.perf_counter()
        closing = False
        if remaining > 0:
            if finished is None:
                time.sleep(remaining)
            elif finished.wait(remaining):
                closing = True
        if finished is not None and finished.is_set():
            closing = True
        deadline = time.perf_counter() + interval
        batch = []
        for _ in range(samples):
            request += 1
            before = time.perf_counter_ns()
            stream.write(f"{request}\n")
            stream.flush()
            try:
                line = replies.get(timeout=5)
            except Empty as error:
                raise ValueError(f"Android clock probe timed out on request {request}") from error
            after = time.perf_counter_ns()
            require(bool(line), "Android clock probe exited before replying")
            batch.append(clock_sample(request, line, before, after))
        batches.append(batch)
        if progress is not None:
            progress(index + 1, count)
        if closing and index > 0:
            break
    return batches


def collect(adb, probe, *, batch_count=2, samples_per_batch=24, interval_seconds=15, progress=None,
            finished=None):
    require(type(batch_count) is int and batch_count >= 2 and type(samples_per_batch) is int
            and samples_per_batch >= 1 and batch_count * samples_per_batch < 2**32
            and math.isfinite(interval_seconds) and interval_seconds > 0, "Invalid clock sampling schedule")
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
                batches = sample_batches(process.stdin, replies, batch_count, samples_per_batch, interval_seconds,
                                         progress, finished)
                process.stdin.close()
                require(process.wait(timeout=5) == 0, "Android clock probe did not exit cleanly")
                thread.join(timeout=5)
                require(not thread.is_alive() and not replies.get(timeout=1), "Unexpected extra clock probe response")
            finally:
                if process.poll() is None:
                    process.kill()
    finally:
        try:
            run("shell", "rm", "-f", remote)
            run("shell", "test", "!", "-e", remote)
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError(f"Could not verify cleanup of {remote} on {SERIAL}") from error
    require(run("shell", "cat", "/proc/sys/kernel/random/boot_id") == boot_id, "Android rebooted during clock collection")
    tightest = [min(batch, key=lambda row: row["pc_after_ns"] - row["pc_before_ns"]) for batch in batches]
    return dict(scope="clock observation brackets; mapping requires separately verified bounds",
                endpoint=SERIAL, device="onyx", boot_id=boot_id, probe_sha256=probe_hash,
                pc_clock=pc_clock, android_clock="libc++ steady_clock bracketed by CLOCK_MONOTONIC",
                requested_schedule=dict(batches=batch_count, samples_per_batch=samples_per_batch,
                                        interval_seconds=interval_seconds),
                temporary_probe_removed=True, narrowest_sample_by_batch=tightest, batches=batches)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--batches", type=int, default=2)
    parser.add_argument("--samples-per-batch", type=int, default=24)
    parser.add_argument("--interval", type=float, default=15, help="Target seconds between batch starts")
    args = parser.parse_args()
    require(not args.out.exists(), "Output already exists")
    def progress(index, total):
        if index in (1, total) or index % 20 == 0:
            print(f"Clock batch {index}/{total} captured", file=sys.stderr, flush=True)

    report = collect(args.adb, args.probe, batch_count=args.batches, samples_per_batch=args.samples_per_batch,
                     interval_seconds=args.interval, progress=progress)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
