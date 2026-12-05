"""Check continuous recognition in the isolated, test-signed PocketVoice APK."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import socket
import struct
import subprocess
import time

from verify_ar1_release_short import CAPACITY_FRAMES, CAPACITY_SHA256


PACKAGE = "com.stt.mobile.ar1validation"
ACTIVITY = f"{PACKAGE}/com.stt.mobile.MainActivity"
SERVICE = f"{PACKAGE}/com.stt.mobile.SttForegroundService"
BUNDLE = f"/data/user/0/{PACKAGE}/files/ar1-06"
PORT = 27000
VOTE_MESSAGES = {
    "HTP vote turbo, RPC polling disabled for validation": "turbo_no_polling",
    "HTP vote turbo, RPC polling 9999 us": "turbo_polling",
    "HTP nominal vote accepted": "nominal_accepted",
    "HTP nominal vote rejected": "nominal_rejected",
}
HEAD_TRACE_MARKERS = (
    "STT_Native: Audio cb:", "STT_Native: Recognize OK ", "STT_Native: Recognize failed ",
    "Qwen3Ar1: AR1 trace: request start", "Qwen3Ar1: AR1 trace: first head complete",
    "Qwen3Ar1: HTP decision:",
    *(f"Qwen3Ar1: {message}" for message in VOTE_MESSAGES),
)


def visible_foreground(snapshot):
    keyguard, activity = snapshot.get("keyguard", ""), snapshot.get("activity", "")
    return ("showing=false" in keyguard and "showing=true" not in keyguard
            and ACTIVITY in activity and "mScreenState=ON" in activity)


def new_head_trace_lines(raw, seen):
    for line in raw.splitlines():
        if (line not in seen and re.match(r"^\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} ", line)
                and any(marker in line for marker in HEAD_TRACE_MARKERS)):
            seen.add(line)
            yield line


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def check_short_cases(rows, version=None):
    cases = {r["case"]: r for r in rows if "case" in r}
    required = {"baseline", "empty-final", "overlong-final", "wire-cancel-in-flight",
                "cancel-in-flight", "after-model-switch"}
    if not required.issubset(cases):
        raise ValueError("Incomplete short-test cases")
    if version == 2:
        capacity = cases.get("context-capacity", {})
        recovery = capacity.get("recovery", {})
        if (capacity.get("completed_heads"), capacity.get("samples"), capacity.get("fixture_sha256"),
                capacity.get("rejected_segment"), recovery.get("segment"), recovery.get("text")) != (
                4, CAPACITY_FRAMES, CAPACITY_SHA256, 411, 412, cases["after-model-switch"]["text"]):
            raise ValueError("Missing frozen capacity limit or same-connection recovery evidence")
    wire = cases["wire-cancel-in-flight"]
    recovery = wire.get("same_connection_recovery", {})
    if (wire.get("text_emitted") is not False or not cases["baseline"].get("text")
            or recovery.get("text") != cases["baseline"]["text"]
            or recovery.get("segment") != wire["segment"] + 1):
        raise ValueError("Missing same-connection recovery after graph cancellation")
    models = [r["model_path"] for r in rows if r.get("backend") == "Recognizer backend: qwen3_asr_ar1_qnn"]
    stops = [r for r in rows if r.get("listener") == "closed" and r.get("intentional_stop")]
    if models != [BUNDLE, BUNDLE.removesuffix("06") + "17"] or len(stops) != 2:
        raise ValueError("Missing model switch or shutdown evidence")


def fixture_inputs(args):
    pair = read_json(args.fixture_receipt / "artifact.json")
    packet = args.packet.read_bytes()
    expected = (args.fixture_receipt / "expected.txt").read_bytes()
    if (hashlib.sha256(packet).hexdigest() != pair["fixture_sha256"]
            or hashlib.sha256(expected).hexdigest() != pair["response_sha256"]):
        raise ValueError("Audio or response fixture differs from the paired reference")
    length, text = expected.split(b"\n", 1)
    if not text.endswith(b"\n") or len(text) - 1 != int(length):
        raise ValueError("Invalid expected response fixture")
    expected_text = text[:-1].decode("utf-8")
    if len(packet) < 12 or packet[:4] != b"ST\x01\x05" or struct.unpack_from(">I", packet, 4)[0] != len(packet) - 8:
        raise ValueError("Expected a complete segmented FINAL audio frame")
    inventory = (args.fixture_receipt / "bundle-sha256.txt").read_text(encoding="utf-8").strip()
    if not inventory or not args.stager.is_file():
        raise ValueError("Missing bundle inventory or stager")
    return pair, inventory, packet, expected_text


def preflight(args, require_current_short=False):
    short = read_json(args.short_receipt / "artifact.json")
    if require_current_short:
        cleanup = args.short_receipt / "cleanup.json"
        if ((short.get("short_receipt_version"), short.get("bundle_inventory_version")) != (2, 1)
                or not cleanup.is_file() or read_json(cleanup).get("cleanup_completed") is not True):
            raise ValueError("Live soak requires current short-test capacity, model inventory and cleanup receipts")
    receipts = read_json(args.short_receipt / "receipts.json")
    with args.apk.open("rb") as apk:
        digest = hashlib.file_digest(apk, "sha256").hexdigest()
    if not receipts["pass"] or digest != short["sha256"] or f"/{PACKAGE}-" not in short["device_apk"]:
        raise ValueError("APK does not match the successful isolated Release short test")
    if args.device and short["device"] != args.device:
        raise ValueError("Short test used a different device")
    check_short_cases(receipts.get("receipts", []), short.get("short_receipt_version"))
    pair, inventory, packet, expected_text = fixture_inputs(args)
    baseline, = [row for row in receipts["receipts"] if row.get("case") == "baseline"]
    if baseline["text"] != expected_text:
        raise ValueError("Short-test text differs from the paired soak fixture")
    if short.get("bundle_inventory_version") == 1:
        staged = (args.short_receipt / "bundle-06-sha256.txt").read_text(encoding="utf-8-sig").strip()
        if staged != inventory:
            raise ValueError("Short-test model or tokenizer differs from the paired soak fixture")
    artifact = dict(apk_sha256=digest, fixture_sha256=pair["fixture_sha256"],
                    response_sha256=pair["response_sha256"], source_short_test=args.short_receipt.name,
                    source_fixture_receipt=args.fixture_receipt.name, model=pair["model"])
    return artifact, inventory, packet, expected_text, struct.unpack_from(">I", packet, len(packet)-4)[0]


def recognize(forward, packet, segment):
    with socket.create_connection(("127.0.0.1", forward), timeout=20) as connection:
        with connection.makefile("rb") as stream:
            connection.sendall(packet)
            for _ in range(32):
                header = stream.read(8)
                if len(header) != 8 or header[:2] != b"ST":
                    raise RuntimeError("Truncated or invalid response header")
                size, = struct.unpack_from(">I", header, 4)
                if size > 1024**2:
                    raise RuntimeError("Unexpected response size")
                data = stream.read(size)
                if len(data) != size or header[2] == 4:
                    raise RuntimeError("Truncated response or server error")
                if header[2] != 2:
                    continue
                if size < 11:
                    raise RuntimeError("Incomplete text frame")
                length, = struct.unpack_from(">I", data)
                observed, = struct.unpack_from(">I", data, size - 4)
                if not header[3] & 4 or length + 10 != size or observed != segment:
                    raise RuntimeError("Response segment or metadata differs from the fixture")
                return data[4:4+length].decode("utf-8")
    raise RuntimeError("No recognition frame")


def parse_resource_sample(raw, pid, started):
    lines = raw.splitlines()
    stat, = [line for line in lines if re.match(r"^\d+ \(", line)]
    fields = stat.rsplit(")", 1)[1].split()
    if int(stat.split()[0]) != int(pid) or int(fields[19]) != int(started):
        raise ValueError("Resource sample came from another process")
    def number(label):
        value, = [line.split(":", 1)[1].strip().split()[0] for line in lines
                  if line.strip().lower().startswith(label.lower() + ":")]
        return int(value)
    return dict(rss_hwm_kib=number("VmHWM"), pss_kib=number("Pss"),
                user_ticks=int(fields[11]), system_ticks=int(fields[12]), battery_percent=number("level"),
                battery_status=number("status"), charge_uah=number("Charge counter"), voltage_mv=number("voltage"))


def run(args, artifact, inventory, packet, expected, segment):
    adb = ("adb", "-s", args.device)

    def command(*argv, timeout=35):
        return subprocess.run(argv, check=True, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout).stdout.strip()

    def shell(script):
        return command(*adb, "shell", script)

    def root(script, timeout=35):
        return command(*adb, "shell", "su -c " + shlex.quote(script), timeout=timeout)

    def listening():
        return bool(root(f"ss -ltn | grep ':{PORT} ' || true"))

    def process():
        return shell(f"pidof {PACKAGE} || true")

    def process_start(pid):
        stat = root(f"cat /proc/{pid}/stat")
        fields = stat.rpartition(")")[2].split()
        if not stat.startswith(f"{pid} (") or len(fields) < 20 or not fields[19].isdecimal():
            raise RuntimeError("Missing validation process start time")
        return fields[19]

    def require_unlocked():
        state = shell("dumpsys window policy | grep showing= || true")
        if "showing=false" not in state or "showing=true" in state:
            raise RuntimeError("Device is locked")
        return state

    def require_visible(pid, started):
        if process() != pid or process_start(pid) != started:
            raise RuntimeError("The validation process changed during the soak")
        snapshot = dict(pid=int(pid), process_start_ticks=int(started), keyguard=require_unlocked(),
                        activity=shell("dumpsys activity activities | grep -m1 topResumedActivity=; "
                                       "dumpsys display | grep -E '^[[:space:]]*mScreenState='"))
        if not visible_foreground(snapshot):
            raise RuntimeError("The validation Activity left the visible foreground")
        return snapshot

    command("adb", "connect", args.device)
    if shell("getprop ro.product.device; getprop ro.soc.model").split() != ["onyx", "SM8735"]:
        raise RuntimeError("Unexpected validation device")
    if shell(f"pm path {PACKAGE} || true") or listening():
        raise RuntimeError("Validation package or listener is already present")
    require_unlocked()

    args.output.mkdir(parents=True)
    anchor = shell("date '+%m-%d %H:%M:%S'") + ".000"
    stage = f"/data/local/tmp/pv-ar1-release-soak-{time.time_ns()}"
    artifact["device"] = args.device
    artifact["boot_id"] = shell("cat /proc/sys/kernel/random/boot_id")
    pid = started = forward = None
    stop_requested = None
    installed = stage_created = start_attempted = False
    summary = dict(requests=0, graceful_stop=False, cleanup_verified=False)
    head_trace_since = anchor
    head_trace_seen = set()

    def sample_resources(phase):
        entries = summary["resource_samples"]
        entry = dict(phase=phase, elapsed_s=time.monotonic()-start)
        entries.append(entry)
        path = args.output / f"resource-sample-{len(entries):03d}.txt"
        try:
            raw = root(f"grep '^VmHWM:' /proc/{pid}/status && grep '^Pss:' /proc/{pid}/smaps_rollup "
                       "&& dumpsys battery | grep -E '^[[:space:]]*(status|level|Charge counter|voltage):' "
                       f"&& cat /proc/{pid}/stat", timeout=6)
            path.write_text(raw + "\n", encoding="utf-8")
            parse_resource_sample(raw, pid, started)
            entry["file"] = path.name
        except (ValueError, IndexError, subprocess.SubprocessError) as exc:
            entry["error"] = str(exc)
        entry["finished_s"] = time.monotonic()-start
        if phase == "start" and "error" in entry:
            raise RuntimeError(f"Could not read initial process resources: {entry['error']}")

    def logs(since):
        return shell(f"logcat -d -v threadtime -T {shlex.quote(since)} --pid={pid}")

    def checkpoint_head_trace():
        nonlocal head_trace_since
        try:
            raw = command(*adb, "shell", f"logcat -d -v threadtime -T {shlex.quote(head_trace_since)} "
                          f"--pid={pid} -s STT_Native:I Qwen3Ar1:I", timeout=10)
        except subprocess.SubprocessError as error:
            summary.setdefault("head_trace_errors", []).append(dict(since=head_trace_since, error=str(error)))
            return
        with (args.output / "head-trace.log").open("a", encoding="utf-8") as stream:
            for line in new_head_trace_lines(raw, head_trace_seen):
                stream.write(line + "\n")
                head_trace_since = line[:14] + ".000"

    def record_pauses():
        events = shell(f"logcat -d -b events -T {shlex.quote(anchor)} -s wm_pause_activity")
        pauses = [line for line in events.splitlines() if ACTIVITY in line]
        (args.output / "foreground-events.log").write_text("".join(line + "\n" for line in pauses), encoding="utf-8")
        return pauses

    def service_running():
        services = shell(f"dumpsys activity services {PACKAGE}")
        return any("ServiceRecord{" in line and SERVICE in line for line in services.splitlines())

    def verify_isolated_state():
        verify_cleanup(shell, listening, command, adb, args.device, forward)
        if shell(f"if [ -e {stage} ]; then echo present; fi"):
            raise RuntimeError("Validation staging directory remains")
        summary["cleanup_verified"] = True

    def stop_service(timeout, receipt, require_stop_logs=True):
        nonlocal stop_requested
        stop_anchor = shell("date '+%m-%d %H:%M:%S'") + ".000"
        stop_requested = time.monotonic()
        root(f"am startservice -n {SERVICE} -a com.stt.mobile.STOP")
        while time.monotonic() - stop_requested < timeout:
            stop_log = logs(stop_anchor)
            stopped = "Engine thread stopped" in stop_log and "PocketVoice foreground service stopped" in stop_log
            if not listening() and not service_running() and (stopped or not require_stop_logs):
                confirmation_ms = (time.monotonic() - stop_requested) * 1000
                (args.output / receipt).write_text(stop_log + "\n", encoding="utf-8")
                if confirmation_ms > timeout * 1000:
                    break
                return confirmation_ms
            time.sleep(0.5)
        raise RuntimeError("Service STOP did not verify resource release")

    def stop_after_failure():
        nonlocal pid
        if (not start_attempted or stop_requested is not None
                or shell("cat /proc/sys/kernel/random/boot_id") != artifact["boot_id"]
                or not service_running()):
            return
        current = process()
        if not re.fullmatch(r"\d+", current) or (pid and current != pid):
            return
        if started is not None and process_start(current) != started:
            return
        pid = current
        startup = started is None
        summary["failure_stop_phase"] = "startup" if startup else "running"
        summary["failure_stop_confirmation_ms"] = stop_service(
            10, "failure-stop.log", require_stop_logs=not startup)

    try:
        shell(f"mkdir {stage}")
        stage_created = True
        command(*adb, "push", str(args.stager), f"{stage}/stage.sh")
        command(*adb, "install", "-g", str(args.apk), timeout=180)
        installed = True
        path = shell(f"pm path {PACKAGE}").removeprefix("package:")
        if not path.startswith("/data/app/") or not path.endswith("/base.apk"):
            raise RuntimeError("Could not identify the isolated installed APK")
        digest = root(f"sha256sum {shlex.quote(path)}").split()[0]
        if digest != artifact["apk_sha256"]:
            raise RuntimeError("Installed APK differs from the offline-verified Release")
        root(f"sh {stage}/stage.sh 06 private")
        actual_inventory = root(f"find {BUNDLE} -type f ! -name 'ar1-*.txt' | sort | xargs sha256sum")
        if actual_inventory != inventory:
            raise RuntimeError("Installed model differs from the frozen fixture model")
        artifact["installed_apk_sha256"] = digest
        artifact["request_segment_base"] = segment
        artifact["polling_mode"] = "default" if args.use_default_polling else "disabled_for_diagnostic"
        (args.output / "artifact.json").write_text(json.dumps(artifact, indent=2) + "\n", encoding="utf-8")
        (args.output / "bundle-sha256.txt").write_text(actual_inventory + "\n", encoding="utf-8")
        markers = [f"{BUNDLE}/ar1-trace.txt"]
        if not args.use_default_polling:
            markers.append(f"{BUNDLE}/ar1-disable-polling.txt")
        marker_paths = " ".join(markers)
        root(f"touch {marker_paths} && restorecon {marker_paths}")
        require_unlocked()
        launching = time.monotonic()
        shell(f"am start -W -n {ACTIVITY} --ez autoStart false --ez keepScreenOnForValidation true")
        start_attempted = True
        root(f"am start-foreground-service -n {SERVICE} -a com.stt.mobile.START --es modelDir {BUNDLE}")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            pid = process()
            if pid and listening():
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("Validation service did not listen")
        ready = time.monotonic()
        startup_log = logs(anchor) if re.fullmatch(r"\d+", pid) else ""
        if "Recognizer backend: qwen3_asr_ar1_qnn" not in startup_log:
            raise RuntimeError("Missing diagnostic PID or QNN initialization receipt")
        summary["launch_to_ready_ms"] = (ready - launching) * 1000
        (args.output / "startup.log").write_text(startup_log + "\n", encoding="utf-8")
        started = process_start(pid)
        forward = int(command(*adb, "forward", "tcp:0", f"tcp:{PORT}"))
        rate = shell("getconf CLK_TCK 2>/dev/null || true")
        if rate.isdecimal() and int(rate) > 0:
            summary["cpu_hz"] = int(rate)
        start = time.monotonic()
        summary.update(resource_samples=[], pid=int(pid), process_start_ticks=int(started))
        (args.output / "memory-before.txt").write_text(shell(f"dumpsys meminfo {PACKAGE}") + "\n",
                                                       encoding="utf-8")
        sample_resources("start")
        next_sample = 300
        with (args.output / "responses.jsonl").open("w", encoding="utf-8") as stream:
            while True:
                now = time.monotonic()-start
                final_request = now >= args.seconds
                if not final_request and now >= next_sample:
                    sample_resources("periodic")
                    next_sample = (int(now) // 300 + 1) * 300
                foreground = require_visible(pid, started)
                thermal_before = shell("dumpsys thermalservice | grep 'Thermal Status:' || true")
                request_segment = (segment + summary["requests"]) % (1 << 32)
                request_packet = packet[:-4] + struct.pack(">I", request_segment)
                before = time.monotonic()
                response = recognize(forward, request_packet, request_segment)
                if response != expected:
                    raise RuntimeError("Recognition differs from the frozen reference")
                finished = time.monotonic()
                elapsed = finished - start
                request_at = before - start
                latency = (finished - before) * 1000
                thermal = shell("dumpsys thermalservice | grep 'Thermal Status:'; cmd battery get -f temp")
                stream.write(json.dumps(dict(request_at_s=request_at, elapsed_s=elapsed, response_ms=latency, segment=request_segment,
                                             text=response, foreground_before=foreground, thermal_before=thermal_before,
                                             thermal=thermal), ensure_ascii=False) + "\n")
                stream.flush()
                summary["requests"] += 1
                checkpoint_head_trace()
                print(f"Request {summary['requests']} accepted at {elapsed:.1f}s", flush=True)
                if final_request:
                    summary["final_request_started_at_s"] = request_at
                    summary["end_request_at_s"] = elapsed
                    break
                time.sleep(max(0, min(args.interval, args.seconds - elapsed) - (time.monotonic() - finished)))
        sample_resources("after-final-request")
        summary["foreground_after_final"] = require_visible(pid, started)
        if record_pauses():
            raise RuntimeError("Validation Activity was paused during the measurement")
        if shell("cat /proc/sys/kernel/random/boot_id") != artifact["boot_id"]:
            raise RuntimeError("Phone rebooted during the soak")

        confirmation_ms = stop_service(30, "stop.log")
        summary.update(graceful_stop=True, stop_request_at_s=stop_requested-start,
                       stop_confirmation_ms=confirmation_ms)
        checkpoint_head_trace()
        (args.output / "memory-after-stop.txt").write_text(shell(f"dumpsys meminfo {PACKAGE}") + "\n",
                                                           encoding="utf-8")
    except (Exception, KeyboardInterrupt) as error:
        summary["failure"] = repr(error)
        raise
    finally:
        cleanup = []
        if "failure" in summary and installed:
            cleanup.extend((("foreground_events", record_pauses), ("stop_after_failure", stop_after_failure)))
        if pid and re.fullmatch(r"\d+", pid):
            if "failure" in summary:
                cleanup.append(("head_trace", checkpoint_head_trace))
            cleanup.append(("logs", lambda: (args.output / "lifecycle.log").write_text(logs(anchor), encoding="utf-8")))
        if forward is not None:
            cleanup.append(("forward", lambda: command(*adb, "forward", "--remove", f"tcp:{forward}")))
        if installed:
            cleanup.append(("uninstall", lambda: command(*adb, "uninstall", PACKAGE)))
        if stage_created:
            cleanup.append(("stage", lambda: shell(f"rm -f {stage}/stage.sh && rmdir {stage}")))
        cleanup.append(("isolated_state", verify_isolated_state))
        for name, action in cleanup:
            try:
                action()
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                summary.setdefault("cleanup_errors", {})[name] = repr(error)
        (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        if "failure" not in summary and summary.get("cleanup_errors"):
            raise RuntimeError("Isolated APK cleanup did not verify")


def verify_cleanup(shell, listening, command, adb, device, forward):
    rows = command(*adb, "forward", "--list").splitlines()
    if (shell(f"pm path {PACKAGE} || true") or listening()
            or any(row.split()[:2] == [device, f"tcp:{forward}"] for row in rows)):
        raise RuntimeError("Validation package, listener or forward remains")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for filename in ("fixture-receipt", "packet"):
        parser.add_argument(f"--{filename}", type=Path, required=True)
    parser.add_argument("--stager", type=Path, required=True, help="Device script from prepare_ar1_release_stager.py")
    parser.add_argument("--apk", type=Path)
    parser.add_argument("--short-receipt", type=Path)
    parser.add_argument("--fixture-preflight", action="store_true", help="Check the paired fixtures before APK short testing")
    parser.add_argument("--preflight", action="store_true", help="verify local inputs without contacting ADB")
    parser.add_argument("--device", help="EasyTier ADB endpoint")
    parser.add_argument("--output", type=Path, help="new evidence directory")
    parser.add_argument("--seconds", type=int, default=1800)
    parser.add_argument("--interval", type=int, default=25)
    parser.add_argument("--use-default-polling", action="store_true",
                        help="Exercise the release runtime policy without the diagnostic polling override")
    args = parser.parse_args()
    if args.seconds < 1800 or args.interval < 2:
        parser.error("a continuous run needs at least 1800 seconds and a minimum 2-second interval")
    if args.fixture_preflight:
        fixture_inputs(args)
        print("Paired soak fixtures verified")
        return
    if not args.apk or not args.short_receipt:
        parser.error("--apk and --short-receipt are required for a soak or its preflight")
    evidence = preflight(args, require_current_short=not args.preflight)
    if args.preflight:
        print(json.dumps(evidence[0], indent=2))
        return
    if not args.device or not args.output:
        parser.error("--device and --output are required to run the soak")
    run(args, *evidence)


if __name__ == "__main__":
    main()
