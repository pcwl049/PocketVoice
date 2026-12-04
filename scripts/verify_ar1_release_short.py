"""Opt-in acceptance probe for the isolated PocketVoice AR1 validation APK."""
import argparse
import hashlib
from io import BytesIO
import json
import os
import queue
import re
import shlex
import socket
import struct
import subprocess
import threading
import time
import wave
from pathlib import Path

PACKAGE = "com.stt.mobile.ar1validation"
COMPONENT = PACKAGE + "/com.stt.mobile.SttForegroundService"
BASE = "/data/user/0/" + PACKAGE + "/files/"
FIXTURE = Path(__file__).resolve().parents[1] / "test_audio" / "zh-short-alt.wav"
ENGINE = "Engine thread stopped"
SERVICE = "PocketVoice foreground service stopped"
RATE = 16000
LONG = 25 * RATE
CAPACITY_FRAMES = 134400
CAPACITY_SHA256 = "58c12867320bbd01eb370845509750106dd6ad4bcfed146cfb4303e62d620315"


def graph_abort_in_request(log, segment):
    callbacks = list(re.finditer(r"Audio cb: [^\n]*?segment=(\d+)\s*$", log, re.MULTILINE))
    for first, following in zip(callbacks, callbacks[1:]):
        if (int(first[1]), int(following[1])) == (segment, segment + 1):
            request = log[first.end():following.start()]
            if "HTP RPC polling reset to 0" not in request or "AR1 request cancelled" not in request:
                raise RuntimeError("Wire cancellation did not close the request and clear polling")
            if "AR1 active QNN graph aborted" not in request:
                return False
            ordered = (r"QnnDsp <E> Graph [^\s]+ failed in execution with err 6031\b"
                       r".*?AR1 active QNN graph aborted.*?HTP RPC polling reset to 0.*?AR1 request cancelled")
            if not re.search(ordered, request, re.DOTALL):
                raise RuntimeError("Incomplete or out-of-order QNN graph abort evidence")
            return True
    raise RuntimeError("Missing adjacent cancellation and recovery audio callbacks")


def adb(*args):
    p = subprocess.run(["adb", *args], capture_output=True,
                       encoding="utf-8", errors="replace", timeout=45)
    if p.returncode:
        raise RuntimeError(p.stderr.strip() or p.stdout.strip() or f"ADB exit {p.returncode}")
    return p.stdout.strip()


def root(s):
    return adb("shell", "su -c " + shlex.quote(s))


def listeners():
    return any(re.search(r":27000(?:\s|$)", line) for line in root("ss -ltn").splitlines())


def pid():
    return root("pidof " + PACKAGE + " || true")


def wait(read, predicate, error, timeout=40):
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if predicate(value):
            return value
        if time.monotonic() >= deadline:
            raise RuntimeError(error)
        time.sleep(0.25)


def fixture(source, min_frames=8000, max_frames=128000):
    with wave.open(str(source) if isinstance(source, Path) else source, "rb") as f:
        n = f.getnframes()
        if (f.getframerate(), f.getnchannels(), f.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("Fixture must be 16 kHz mono PCM16")
        if not min_frames <= n <= max_frames:
            raise ValueError(f"Fixture must contain {min_frames}–{max_frames} frames")
        raw = f.readframes(n)
    if len(raw) != n * 2 or not any(raw):
        raise ValueError("Fixture is truncated or silent")
    return struct.pack(f"<{n}f", *(x / 32768 for (x,) in struct.iter_unpack("<h", raw)))


def capacity_fixture(path):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != CAPACITY_SHA256:
        raise ValueError("Capacity fixture differs from the frozen 1.7B input")
    return fixture(BytesIO(data), CAPACITY_FRAMES, CAPACITY_FRAMES)


def send(sock, pcm, segment, flags=5):
    # common/wire_codec.h: big-endian fields and segment ID, little-endian PCM.
    sock.settimeout(10)
    sock.sendall(struct.pack(">HBBIIH", 0x5354, 1, flags, len(pcm) + 10, RATE, 1)
                 + pcm + struct.pack(">I", segment))


def read_exact(sock, n, end):
    out = bytearray()
    while len(out) < n:
        remain = end - time.monotonic()
        if remain <= 0:
            raise TimeoutError("Response deadline elapsed")
        sock.settimeout(remain)
        chunk = sock.recv(n - len(out))
        if not chunk:
            raise EOFError("Connection closed before the response")
        out.extend(chunk)
    return out


def text(sock, segment):
    deadline = time.monotonic() + 40
    h = read_exact(sock, 8, deadline)
    magic, kind, flags, size = struct.unpack(">HBBI", h)
    if (magic, kind) != (0x5354, 2) or not flags & 4 or not 10 <= size <= 1048576:
        raise RuntimeError(f"Unexpected response frame: {tuple(h)}")
    body = read_exact(sock, size, deadline)
    length, = struct.unpack_from(">I", body)
    received, = struct.unpack_from(">I", body, size - 4)
    if length != size - 10 or received != segment or not body[4:4 + length].decode().strip():
        raise RuntimeError(f"Expected nonempty text for segment {segment}; received {received}")
    return {"segment": received, "text_bytes": length, "text": body[4:4 + length].decode()}


def has_fallback_route(log, process, segment, samples, fallback):
    pattern = re.compile(r"^\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} +(\d+) +(\d+) [A-Z] ([^:]+): (.*)$")
    lines = [match.groups() for line in log.splitlines() if (match := pattern.fullmatch(line))
             and match[1] == process]
    expected = re.compile(rf"Audio cb: .*?, {samples} samples, segment={segment}$")
    starts = [i for i, (_, _, tag, message) in enumerate(lines)
              if tag == "STT_Native" and expected.fullmatch(message)]
    if len(starts) != 1:
        return False
    index = starts[0]
    worker = lines[index][1]
    entries = []
    for _, tid, tag, message in lines[index+1:]:
        if tag == "STT_Native" and message.startswith("Audio cb:"):
            break
        if tid == worker:
            entries.append(f"{tag}: {message}")
    request = "\n".join(entries)
    if (sum(line.startswith("STT_Native: Recognize OK in ") for line in entries) != 1
            or any(marker in request for marker in ("Recognize failed in ", "AR1 request cancelled",
                                                     "AR1 active QNN graph aborted", "failed in execution with err 6031"))):
        return False
    ar1 = "Qwen3Ar1: AR1 trace: "
    first = ar1 + "first head complete"
    decode = ar1 + "decode head complete"
    ar1_events = [line for line in entries if line in (first, decode) or line.startswith("Qwen3Ar1: Decode")]
    cpu = "STT_Engine: Selected backend: qwen3_asr_cpu"
    retry = "STT_Engine: Qwen3 AR1 utterance retried on CPU"
    common = re.escape(ar1 + "request start") + r".*?" + re.escape(first)
    if not fallback:
        return (ar1_events[:1] == [first] and all(line in (first, decode) for line in ar1_events)
                and not any(marker in request for marker in (cpu, retry, "STT_GATE_D1: decode_start"))
                and re.search(common + r".*?STT_Native: Recognize OK in ", request, re.DOTALL) is not None)
    exhausted = "Qwen3Ar1: Decode: AR1 token budget exhausted before EOS"
    ordered = (common + (r".*?" + re.escape(decode)) * 3 + r".*?" + re.escape(exhausted)
               + r".*?" + re.escape(cpu) + r".*?STT_GATE_D1: init_done\b.*?" + re.escape(retry)
               + rf".*?STT_GATE_D1: audio_duration_ms=\d+ audio_samples={samples}\b"
               + r".*?STT_GATE_D1: decode_done\b.*?STT_Native: Recognize OK in ")
    return (ar1_events == [first, decode, decode, decode, exhausted]
            and re.search(ordered, request, re.DOTALL) is not None)


class Probe:
    port = None
    process = None
    owned = False

    def __init__(self):
        self.receipts = []

    def log(self):
        return adb("shell", f"logcat -d -v threadtime --pid={self.process} -T " + shlex.quote(self.anchor))

    def after(self, baseline):
        def read():
            now = self.log()
            if not now.startswith(baseline):
                raise RuntimeError("PID-scoped log rotated; cannot attribute fresh receipts")
            return now[len(baseline):]
        return read

    def start(self, path):
        if listeners():
            raise RuntimeError("Refusing to replace existing listener")
        baseline = self.log() if self.process else ""
        old_pid = self.process
        self.owned = True
        command = f"am start-foreground-service -n {COMPONENT} -a com.stt.mobile.START --es modelDir "
        if "Starting service:" not in root(command + shlex.quote(path)):
            raise RuntimeError("START dispatch not confirmed")
        self.process = wait(pid, str.isdecimal, "No unique validation PID")
        if old_pid != self.process:
            baseline = ""
        init = "nativeInit: " + path
        backend = "Recognizer backend: qwen3_asr_ar1_qnn"
        wait(self.after(baseline), lambda s: init in s and backend in s.split(init, 1)[1]
             and "Server listening on port 27000" in s.split(init, 1)[1],
             "No fresh model/backend/listening receipts")
        wait(listeners, bool, "Port did not listen")
        self.receipts.append({"model_path": path, "pid": self.process, "backend": backend})

    def stop(self):
        baseline = self.log()
        self.stop_intent()
        self.await_stopped(baseline)

    def await_stopped(self, baseline):
        wait(self.after(baseline), lambda s: ENGINE in s and SERVICE in s,
             "No fresh engine/service shutdown receipts")
        wait(listeners, lambda s: not s, "Port still listening after STOP")
        self.owned = False
        self.receipts.append({"intentional_stop": [ENGINE, SERVICE], "listener": "closed"})

    @staticmethod
    def stop_intent():
        if "Starting service:" not in root(f"am startservice -n {COMPONENT} -a com.stt.mobile.STOP"):
            raise RuntimeError("STOP dispatch not confirmed")

    def connect(self):
        return socket.create_connection(("127.0.0.1", self.port), timeout=5)

    def good(self, pcm, segment, case):
        with self.connect() as sock:
            send(sock, pcm, segment)
            self.receipts.append({"case": case, **text(sock, segment)})

    def capacity_fallback(self, pcm, capacity_pcm):
        responses = []
        with self.connect() as sock:
            for segment, samples, fallback in ((401, pcm, False), (411, capacity_pcm, True), (412, pcm, False)):
                baseline = self.log()
                send(sock, samples, segment)
                response = text(sock, segment)
                wait(self.after(baseline), lambda log: has_fallback_route(log, self.process, segment, len(samples) // 4, fallback),
                     f"Segment {segment} did not log the expected recognition route")
                responses.append(response)
        before, retried, after = responses
        if pid() != self.process or before["text"] != after["text"]:
            raise RuntimeError("The next 1.7B AR1 request did not match the original process and response")
        self.receipts.append(dict(case="context-capacity-cpu-fallback", completed_heads=4,
                                  fixture_sha256=CAPACITY_SHA256, same_connection=True, pid=self.process,
                                  baseline=before, cpu=retried, recovery=after))

    def reject(self, pcm, segment, good_pcm, case, expected, completed_heads=None):
        n = len(pcm) // 4
        baseline = self.log()
        callback = re.compile(rf"Audio cb: .*?, {n} samples, segment={segment}\b")
        def accept(log):
            match = callback.search(log)
            if not match:
                return False
            tail = log[match.end():].split("Audio cb:", 1)[0]
            if not all(re.search(p, tail) for p in expected):
                return False
            if completed_heads is not None:
                heads = re.findall(r"AR1 trace: (first|decode) head complete", tail)
                if heads != ["first"] + ["decode"] * (completed_heads - 1):
                    raise RuntimeError(f"{case}: expected {completed_heads} completed Head calls, got {heads}")
            return True
        with self.connect() as sock:
            send(sock, pcm, segment)
            wait(self.after(baseline), accept, f"{case}: no fresh correlated rejection")
            # No error/ack packet is expected. On the same socket, any early
            # unwanted frame will fail the next strict response/segment check.
            send(sock, good_pcm, segment + 1)
            result = text(sock, segment + 1)
        receipt = {"case": case, "rejected_segment": segment, "samples": n,
                   "log_patterns": expected, "recovery": result}
        if completed_heads is not None:
            receipt["completed_heads"] = completed_heads
        self.receipts.append(receipt)

    def cancel_active(self, pcm):
        samples = 7 * RATE
        long_pcm = (pcm * ((samples * 4 + len(pcm) - 1) // len(pcm)))[:samples * 4]
        baseline = self.log()
        # Replay from the run anchor so a late logcat attachment cannot miss
        # the unique segment callback or its first inference marker.
        anchor = shlex.quote(self.anchor)
        watch = (f"echo watch-ready; timeout 8 logcat -T {anchor} --pid={self.process} | "
                 "while IFS= read -r line; do "
                 'case "$line" in *"Audio cb:"*"segment=351") armed=1;; esac; '
                 'if [ "${armed:-0}" = 1 ]; then case "$line" in *"AR1 trace: request start"*) '
                 f"am startservice -n {COMPONENT} -a com.stt.mobile.STOP; break;; esac; fi; done")
        argv = ["adb", "shell", "su -c " + shlex.quote(watch)]
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf8", errors="replace") as observer:
            try:
                if observer.stdout.readline().strip() != "watch-ready":
                    raise RuntimeError("Device cancellation watcher did not start")
                with self.connect() as sock:
                    send(sock, long_pcm, 351)
                    output = observer.communicate(timeout=12)[0]
                    if "Starting service:" not in output:
                        raise RuntimeError(f"Device watcher did not dispatch STOP: {output[-400:]}")
                    self.await_stopped(baseline)
                    sock.settimeout(3)
                    if sock.recv(1):
                        raise RuntimeError("Cancelled segment already received output")
            finally:
                if observer.poll() is None:
                    observer.kill()
        end = self.after(baseline)()
        if "AR1 request cancelled" not in end:
            raise RuntimeError("No AR1 cancellation receipt")
        self.receipts.append({"case": "cancel-in-flight", "segment": 351, "text_emitted": False})

    def cancel_request(self, pcm, segment, stage):
        samples = 7 * RATE
        long_pcm = (pcm * ((samples * 4 + len(pcm) - 1) // len(pcm)))[:samples * 4]
        baseline = self.log()
        milestones = queue.Queue()
        with subprocess.Popen(
            ["adb", "shell", f"echo watch-ready; exec logcat -T {shlex.quote(self.anchor)} --pid={self.process}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf8", errors="replace",
        ) as observer:
            def watch():
                armed = False
                for line in observer.stdout:
                    if line.strip() == "watch-ready":
                        milestones.put("ready")
                    if "Audio cb:" in line and line.rstrip().endswith(f"segment={segment}"):
                        armed = True
                    if armed and stage in line:
                        milestones.put("active")
                        return

            reader = threading.Thread(target=watch, daemon=True)
            reader.start()
            try:
                if milestones.get(timeout=5) != "ready":
                    raise RuntimeError("Wire cancellation observer was not ready")
                with self.connect() as sock:
                    send(sock, long_pcm, segment)
                    if milestones.get(timeout=8) != "active":
                        raise RuntimeError("No in-flight request observed before wire cancellation")
                    send(sock, b"", segment, flags=6)
                    send(sock, pcm, segment + 1)
                    recovery = text(sock, segment + 1)
                    baseline_text = next(r["text"] for r in self.receipts if r.get("case") == "baseline")
                    if recovery["text"] != baseline_text:
                        raise RuntimeError("Recovery text differs from the baseline")
                    sock.settimeout(0.4)
                    try:
                        if sock.recv(1):
                            raise RuntimeError("Unexpected output after same-connection recovery")
                    except TimeoutError:
                        pass
            except queue.Empty as exc:
                raise RuntimeError("Timed out waiting for wire cancellation observer") from exc
            finally:
                observer.kill()
                reader.join(timeout=2)

        in_graph = graph_abort_in_request(self.after(baseline)(), segment)
        if not in_graph:
            self.receipts.append({"case": "wire-cancel-at-boundary", "segment": segment,
                                  "same_connection_recovery": recovery})
            return False
        self.receipts.append({"case": "wire-cancel-in-flight", "segment": segment,
                              "text_emitted": False, "same_connection_recovery": recovery})
        return True

    def run(self, initial, second, pcm, visible, cancel, injected_rpc, wire_cancel, capacity_pcm=None,
            cpu_fallback=False):
        if adb("shell", "getprop ro.product.device; getprop ro.soc.model").split() != ["onyx", "SM8735"]:
            raise RuntimeError("Unexpected device identity")
        if not adb("shell", "pm path " + PACKAGE).startswith("package:"):
            raise RuntimeError("Validation APK is not installed")
        existing_pid = pid()
        if listeners() or (existing_pid and not visible):
            raise RuntimeError("Validation package or port 27000 already active")
        if existing_pid:
            window = adb("shell", "dumpsys window | grep mHoldScreenWindow")
            if not existing_pid.isdecimal() or PACKAGE not in window:
                raise RuntimeError("Prelaunched validation Activity does not hold the screen")
        for path in (initial, second) if not cpu_fallback else (second,):
            if root("test -r " + shlex.quote(path + "/qwen3_ar1.txt") + " && echo ready || true") != "ready":
                raise RuntimeError("Missing staged AR1 bundle: " + path)
        self.anchor = adb("shell", "date '+%m-%d %H:%M:%S'") + ".000"
        try:
            if visible and not existing_pid:
                adb("shell", "pm grant " + PACKAGE + " android.permission.POST_NOTIFICATIONS")
                adb("shell", f"am start -W -n {PACKAGE}/com.stt.mobile.MainActivity "
                    "--ez keepScreenOnForValidation true")
            self.start(second if cpu_fallback else initial)
            allocated = adb("forward", "tcp:0", "tcp:27000")
            if not allocated.isascii() or not allocated.isdecimal() or not 0 < int(allocated) < 65536:
                raise RuntimeError("ADB forward did not return a valid port")
            self.port = int(allocated)
            if cpu_fallback:
                self.capacity_fallback(pcm, capacity_pcm)
                self.stop()
                return
            self.good(pcm, 101, "baseline")
            self.reject(b"", 201, pcm, "empty-final", ["Too short, skipping"])
            # 25 s is beyond both validated AR1 limits (8 s / 24 s), under the wire cap.
            self.reject(b"\0" * (LONG * 4), 301, pcm, "overlong-final",
                        ["Decode: Audio outside validated AR1 range",
                         r"Recognize failed in \d+ ms: backend failure"])
            if injected_rpc:
                marker = shlex.quote(initial + "/ar1-inject-graph-failure-once.txt")
                root(f"touch {marker} && restorecon {marker}")
                self.reject(pcm, 331, pcm, "injected-graph-error",
                            ["HTP RPC polling reset to 0", "Decode injected graphExecute failure",
                             r"Recognize failed in \d+ ms: backend failure"])
                if root(f"test -f {marker} && echo marker_exists || true"):
                    raise RuntimeError("One-shot failure marker was not consumed")
            if wire_cancel:
                stages = ("AR1 trace: audio window start", "AR1 trace: audio CNN start",
                          "AR1 trace: prefill start", "AR1 trace: first head complete",
                          "AR1 trace: decode head start", "AR1 trace: prefill complete")
                # Early markers give the CANCEL time to reach prefill over remote ADB.
                if not any(self.cancel_request(pcm, segment, stage)
                           for segment, stage in zip(range(341, 341 + 2 * len(stages), 2), stages)):
                    raise RuntimeError("No cancellation interrupted an active QNN graph")
            if cancel:
                self.cancel_active(pcm)
            else:
                self.stop()
            # START while running ignores a new modelDir; STOP/START is required.
            self.start(second)
            self.good(pcm, 401, "after-model-switch")
            if capacity_pcm is not None:
                self.reject(capacity_pcm, 411, pcm, "context-capacity",
                            ["Decode: AR1 token budget exhausted before EOS",
                             r"Recognize failed in \d+ ms: backend failure"], completed_heads=4)
                if self.receipts[-1]["recovery"]["text"] != self.receipts[-2]["text"]:
                    raise RuntimeError("Capacity recovery text differs from the 1.7B baseline")
                self.receipts[-1]["fixture_sha256"] = CAPACITY_SHA256
            self.stop()
        finally:
            try:
                if self.owned and pid():
                    self.stop_intent()
                    wait(listeners, lambda s: not s, "Cleanup STOP did not close listener")
            finally:
                if self.port is not None:
                    adb("forward", "--remove", f"tcp:{self.port}")
                    if any(row.split()[:2] == [os.environ["ANDROID_SERIAL"], f"tcp:{self.port}"]
                           for row in adb("forward", "--list").splitlines()):
                        raise RuntimeError("Validation forwarding remains after removal")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run", action="store_true", help="Actually use the preconnected ADB device")
    p.add_argument("--device", required=True, help="Explicit ADB device address")
    p.add_argument("--initial", default="ar1-06")
    p.add_argument("--switch-to", help="Distinct staged AR1 bundle basename, required with --run")
    p.add_argument("--fixture", type=Path, default=FIXTURE)
    p.add_argument("--capacity-fixture", type=Path, help="Frozen 8.4 s PCM fixture that uses 124 slots on ar1-17")
    p.add_argument("--cpu-fallback", action="store_true", help="Run only the CPU retry with a staged CPU model")
    p.add_argument("--visible", action="store_true", help="keep the isolated Activity visible during testing")
    p.add_argument("--cancel", action="store_true", help="test STOP during active AR1 inference")
    p.add_argument("--wire-cancel", action="store_true", help="test wire CANCEL during active AR1 inference")
    p.add_argument("--injected-rpc", action="store_true", help="test the one-shot diagnostic graph failure")
    a = p.parse_args()
    for name in (a.initial, a.switch_to):
        if name is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
            p.error("Bundle names must be simple basenames under the validation APK files directory")
    if a.initial == a.switch_to or (a.run and not a.switch_to):
        p.error("--switch-to must name a different staged bundle")
    if a.capacity_fixture and a.switch_to != "ar1-17":
        p.error("--capacity-fixture requires the staged ar1-17 model")
    if a.cpu_fallback and (not a.capacity_fixture or a.injected_rpc or a.cancel or a.wire_cancel):
        p.error("--cpu-fallback requires --capacity-fixture and runs separately from cancellation and fault tests")
    initial, second = BASE + a.initial, BASE + a.switch_to if a.switch_to else None
    if not a.run:
        cases = ["baseline", "empty + recovery", "25 s long + recovery"]
        if a.injected_rpc:
            cases.append("one-shot injected graph failure + recovery")
        if a.wire_cancel:
            cases.append("in-flight wire CANCEL + same connection recovery")
        cases.append("in-flight cancel + STOP" if a.cancel else "STOP receipts")
        cases.append("new path/backend + text")
        if a.capacity_fixture:
            capacity_fixture(a.capacity_fixture)
            cases.append("1.7B four-token capacity limit + same connection recovery")
        cases.append("final STOP")
        if a.cpu_fallback:
            cases = ["1.7B AR1 baseline, four-token capacity CPU retry, AR1 recovery on one socket", "STOP receipts"]
        print(json.dumps({"dry_run": True, "device": a.device, "package": PACKAGE,
                          "initial": second if a.cpu_fallback else initial,
                          "switch_to": None if a.cpu_fallback else second, "fixture": str(a.fixture),
                          "cases": cases}, indent=2))
        return 0
    os.environ["ANDROID_SERIAL"] = a.device
    probe = Probe()
    try:
        capacity_pcm = capacity_fixture(a.capacity_fixture) if a.capacity_fixture else None
        probe.run(initial, second, fixture(a.fixture), a.visible, a.cancel, a.injected_rpc, a.wire_cancel,
                  capacity_pcm, a.cpu_fallback)
    except (RuntimeError, OSError, ValueError, EOFError, wave.Error, subprocess.SubprocessError) as exc:
        print(json.dumps({"pass": False, "error": str(exc), "receipts": probe.receipts}, indent=2))
        return 1
    print(json.dumps({"pass": True, "receipts": probe.receipts}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
