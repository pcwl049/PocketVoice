"""Exercise the exact Windows PC replay with Debian CPU ASR and a loopback OSC observer."""
import argparse
from collections import Counter
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from queue import Queue
import re
import shlex
import socket
import struct
import subprocess
from threading import Event, Thread
import time
import wave

from pv_next_audio_outcomes import AUDIO, delivery_issues, non_target_evaluated_samples, summarize
from pv_next_eval import require


PC_SHA = "e3e0b0bbb2c2f576d3fab53ac5e72a3103bb6b75c807f2a45e40975fcc8cdcc5"
CAPACITY = 128000
LOOPBACK = "127.0.0.1"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def prepare(repo, out):
    base = repo / "build/next/R01"
    demand, fsd = base / "demand-dnegative-review", base / "fsd50k-dev-negative-pilot"
    cases = [("spoken-control", "positive_control", repo / "test_audio/zh-intro.wav", None)]
    for row in json.loads((demand / "source-receipts.json").read_bytes())["verified_members"]:
        cases.append((row["scene"], "unreviewed_environmental_audio", demand / row["file"], row["file_sha256"]))
    for row in json.loads((fsd / "acquisition.json").read_bytes())["rows"]:
        uid = row["freesound_id"]
        require(uid.isdecimal(), "Invalid FSD50K fixture ID")
        cases.append((uid, row["category"], fsd / f"{uid}.wav", row["wav_sha256"]))
    require(len(cases) == 15, "Unexpected frozen development replay case count")
    require(all(re.fullmatch(r"[a-zA-Z0-9_-]+", uid) for uid, *_ in cases), "Invalid replay case name")
    out.mkdir()
    manifest = []
    for uid, category, source, expected in cases:
        source_sha = digest(source)
        require(expected is None or source_sha == expected, "Published replay input identity changed")
        wav = out / f"{uid}.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(source),
                        "-map_metadata", "-1", "-fflags", "+bitexact", "-ac", "1", "-ar", "16000",
                        "-c:a", "pcm_s16le", str(wav)], check=True, timeout=30)
        with wave.open(str(wav), "rb") as stream:
            require(stream.getparams()[:3] == (1, 2, 16000), "Unexpected normalized replay format")
            samples = stream.getnframes()
        manifest.append(dict(id=uid, category=category, wav=wav.name, samples=samples, wav_sha256=digest(wav),
                             original_sha256=source_sha, candidate_exposure_only=category != "positive_control"))
    save(out / "manifest.json", manifest)


def read_exact(peer, size):
    received = bytearray()
    while len(received) < size:
        data = peer.recv(size - len(received))
        if not data:
            if received:
                raise ValueError("Truncated replay frame")
            return b""
        received.extend(data)
    return bytes(received)


def frame(kind, flags, payload):
    return struct.pack(">HBBI", 0x5354, kind, flags, len(payload)) + payload


def control(kind, value=0):
    return frame(5, 0, b"PV\x01" + bytes([kind]) + struct.pack(">I", value))


def collect_osc(receiver, stop, packets):
    receiver.settimeout(0.2)
    while True:
        try:
            raw = receiver.recv(65536)
        except (socket.timeout, TimeoutError):
            if stop.is_set():
                return
            continue
        if not raw.startswith(b"/chatbox/input\0"):
            continue
        fields, offset = [], 0
        try:
            for _ in range(3):
                end = raw.index(0, offset)
                padded = (end + 4) & ~3
                require(padded <= len(raw) and not any(raw[end:padded]), "Invalid OSC padding")
                fields.append(raw[offset:end])
                offset = padded
            require(fields[1] in {b",sTF", b",sFF"} and offset == len(raw), "Invalid ChatBox frame")
            fields[2].decode("utf-8")
            kind = "text" if fields[2] else "clear"
        except ValueError:
            kind = "malformed"
        packets.append(dict(kind=kind, sha256=sha256(raw).hexdigest(), bytes=len(raw)))


def answer(peer, worker, output, observed):
    require(read_exact(peer, 16) == control(1), "PC did not request hard capacity")
    peer.sendall(control(2, CAPACITY))
    events = {"Speech": 1, "Music": 2, "Noise": 3}
    seen = set()
    while header := read_exact(peer, 8):
        magic, kind, flags, size = struct.unpack(">HBBI", header)
        require(magic == 0x5354 and 0 < size <= CAPACITY * 4 + 10, "Unexpected PC replay message")
        body = read_exact(peer, size)
        require(len(body) == size, "PC closed during a replay message")
        if kind == 5:
            require(flags == 0 and frame(kind, flags, body) in {control(4), control(6)}, "Unexpected replay control")
            continue
        rate, channels = struct.unpack(">IH", body[:6])
        segment, = struct.unpack(">I", body[-4:])
        pcm = body[6:-4]
        require((kind, flags, rate, channels) == (1, 5, 16000, 1) and len(pcm) % 4 == 0
                and len(pcm) >= 4 and segment not in seen, "Unexpected, repeated or non-final PCM request")
        seen.add(segment)
        peer.sendall(control(8, segment))
        worker.stdin.write(struct.pack("<I", len(pcm) // 4) + pcm)
        worker.stdin.flush()
        result = json.loads(output.get(timeout=25))
        require(result["pcm_sha256"] == sha256(pcm).hexdigest(), "CPU worker received different bytes")
        raw = result["text"].encode("utf-8")
        if raw:
            event = result["event"].removeprefix("<|").removesuffix("|>")
            reply = struct.pack(">I", len(raw)) + raw + struct.pack(">BBI", 7, events.get(event, 0), segment)
            peer.sendall(frame(2, 7, reply))
        else:
            peer.sendall(control(3, segment))
        observed.append(dict(segment=segment, samples=len(pcm) // 4, pcm_sha256=result["pcm_sha256"],
                             terminal="text" if raw else "no_text", event=result["event"], text_bytes=len(raw),
                             raw_text_sha256=sha256(raw).hexdigest()))


def run_case(archive, inputs, spec, root, worker, output):
    case = root / spec["id"]
    case.mkdir()
    wav = inputs / spec["wav"]
    require(digest(wav) == spec["wav_sha256"], "Input WAV no longer matches the frozen manifest")
    transcript, packets = [], []
    with socket.socket() as listener, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        listener.bind((LOOPBACK, 0))
        listener.listen(1)
        listener.settimeout(20)
        udp.bind((LOOPBACK, 0))
        config = json.loads((archive / "config.json").read_text(encoding="utf-8-sig"))
        config["network"].update(mode="wifi", host=LOOPBACK, port=listener.getsockname()[1])
        config["osc"]["send"].update(ip=LOOPBACK, port=udp.getsockname()[1])
        config["vad"]["model"] = str(archive / "models/fireredvad")
        save(case / "config.json", config)
        stop = Event()
        receiver = Thread(target=collect_osc, args=(udp, stop, packets))
        receiver.start()
        try:
            with (case / "console.log").open("xb") as log:
                command = [str(archive / "stt_pc.exe"), "--realtime-wav-vad", str(wav), "--no-webview"]
                if spec["candidate_exposure_only"]:
                    command.append("--non-target-input")
                process = subprocess.Popen(command, cwd=case, stdin=subprocess.DEVNULL, stdout=log,
                                           stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
                                           env=dict(os.environ, LOCALAPPDATA=str(case)))
                try:
                    with listener.accept()[0] as peer:
                        peer.settimeout(spec["samples"] / 16000 + 40)
                        answer(peer, worker, output, transcript)
                    exit_code = process.wait(timeout=45)
                    time.sleep(0.25)
                finally:
                    if process.poll() is None:
                        process.terminate()
                        process.wait(timeout=10)
        finally:
            stop.set()
            receiver.join()
            save(case / "worker-terminals.json", transcript)
            save(case / "osc-datagrams.json", packets)
    console = (case / "console.log").read_text(encoding="utf-8-sig")
    outcome = summarize(console, allow_empty_audio=spec["candidate_exposure_only"])
    counts = Counter(item["kind"] for item in packets)
    issues = delivery_issues(console, outcome, counts)
    pc_terminals = {int(segment): event for event, segment, _, _, _ in AUDIO.findall(console) if event in {"text", "no_text"}}
    worker_terminals = {row["segment"]: row["terminal"] for row in transcript}
    require(exit_code == 0 and not issues and outcome["audio_segments"] == len(transcript)
            and outcome["input_samples"] == spec["samples"],
            "PC replay did not complete and reconcile every received PCM request")
    require(pc_terminals == worker_terminals, "PC terminal types differ from actual Debian recognition")
    coverage = None
    if spec["candidate_exposure_only"]:
        require("[Replay] non_target_transport=complete" in console, "Missing non-target transport proof")
        coverage = non_target_evaluated_samples(console, outcome, spec["samples"])
    else:
        require(counts["text"] and any(row["terminal"] == "text" for row in transcript),
                "Recognized speech control did not reach the OSC observer")
    report = dict(**spec, exit_code=exit_code, covered_samples=coverage, text_datagrams=counts["text"],
                  worker_segments=len(transcript), worker_text=sum(row["terminal"] == "text" for row in transcript),
                  max_replay_lag_ms=outcome["max_replay_lag_ms"])
    save(case / "result.json", report)
    return report


def run(archive, inputs, remote_model, out, *, itn_off=False):
    require(digest(archive / "stt_pc.exe") == PC_SHA, "Windows application identity changed")
    cases = json.loads((inputs / "manifest.json").read_bytes())
    require(len(cases) == 15 and len({case["id"] for case in cases}) == 15
            and all(re.fullmatch(r"[a-zA-Z0-9_-]+", case["id"]) and case["wav"] == f'{case["id"]}.wav'
                    for case in cases), "Invalid or duplicate replay case identity")
    out.mkdir()
    command = ("cd /mnt/win-projects/PocketVoice-Next && OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 "
               f"python3 -B research/next/pv_next_cpu_replay_worker.py --model {shlex.quote(remote_model)}")
    if itn_off:
        command += " --itn-off"
    output = Queue()
    with (out / "worker-stderr.log").open("xb") as errors:
        worker = subprocess.Popen([r"C:\Program Files\Git\usr\bin\ssh.exe", "-T", "-o", "BatchMode=yes", "-o",
                                   "ConnectTimeout=5", "debian-server", command], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=errors, creationflags=subprocess.CREATE_NO_WINDOW)
        def receive_lines():
            for line in worker.stdout:
                output.put(line)
            output.put(b"")

        reader = Thread(target=receive_lines, daemon=True)
        reader.start()
        try:
            ready = json.loads(output.get(timeout=40))
            require(ready["ready"] is True and ready["backend"] == "sensevoice_cpu"
                    and ready["use_itn"] is (not itn_off), "Unexpected ASR worker or development ITN setting")
            save(out / "worker.json", ready)
            observed = []
            for case in cases:
                print(f"Starting {case['id']}", flush=True)
                receipt = run_case(archive, inputs, case, out, worker, output)
                observed.append(receipt)
                print(json.dumps(receipt), flush=True)
        finally:
            worker.stdin.close()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.terminate()
                worker.wait(timeout=10)
    require(worker.returncode == 0, "Debian CPU worker did not exit cleanly")
    save(out / "report.json", dict(scope="exact Windows replay, Debian CPU surrogate, independent loopback OSC",
                                   pc_sha256=PC_SHA, worker=ready, cases=observed, qualifies_g04=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--out", required=True, type=Path)
    replay = sub.add_parser("run")
    for name in ("archive", "inputs", "out"):
        replay.add_argument("--" + name, required=True, type=Path)
    replay.add_argument("--remote-model", required=True)
    replay.add_argument("--itn-off", action="store_true", help="Run the development ITN-off arm")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(Path(__file__).resolve().parents[2], args.out.resolve())
    else:
        run(args.archive.resolve(), args.inputs.resolve(), args.remote_model, args.out.resolve(), itn_off=args.itn_off)


if __name__ == "__main__":
    main()
