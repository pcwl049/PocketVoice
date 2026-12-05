"""Prepare an acceptance fixture from a covered Head and matching runner tape."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
from zipfile import ZipFile

from verify_ar1_release_short import FIXTURE, RATE, fixture


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def clip_tokens(log):
    clips = []
    current = None
    for line in log.read_text(encoding="utf-8-sig").splitlines():
        fields = line.split(",")
        if fields[0] == "wav":
            if current is not None:
                raise ValueError("Incomplete target clip in the HTP runner log")
            if fields[1] == "clip-0.wav":
                current = []
        elif current is not None:
            if fields[0] == "token":
                if int(fields[1]) != len(current):
                    raise ValueError("Token indices are not consecutive")
                current.append(int(fields[2]))
            elif fields[0] == "stop":
                if fields[1] != "eos" or not current or current[-1] not in (151643, 151645):
                    raise ValueError("Runner clip did not complete with EOS")
                clips.append(current)
                current = None
    if current is not None or not clips or any(clip != clips[0] for clip in clips):
        raise ValueError("Target clip did not repeat with the same tokens and EOS")
    return clips[0]


def prepare(manifest_path, m0_archive, replay, stock_fixture, packet_path, output):
    manifest = load(manifest_path)
    stock_head = manifest["models"]["06"]["bundle"]["head.bin"]
    with ZipFile(m0_archive) as archive:
        covered_run = json.loads(archive.read("ascend-htp-06-head-cover-formal/run.json"))
    with (replay / "covered.bin").open("rb") as model:
        covered_head = hashlib.file_digest(model, "sha256").hexdigest()
    if covered_head == stock_head or covered_head != covered_run["head_sha256"]:
        raise ValueError("Head differs from the covered ASCEND run")

    wave, = [item for item in load(replay / "wave-selection.json") if item["file"] == "clip-0.wav"]
    wav_sha = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    pcm = fixture(FIXTURE)
    packet = packet_path.read_bytes()
    header_size = struct.calcsize(">HBBIIH")
    expected_header = (0x5354, 1, 5, len(pcm) + 10, RATE, 1)
    if (wave["sha256"] != wav_sha or wave["frames"] * 4 != len(pcm)
            or len(packet) != header_size + len(pcm) + 4
            or struct.unpack_from(">HBBIIH", packet) != expected_header or packet[header_size:-4] != pcm):
        raise ValueError("Runner WAV and APK audio frame differ")
    tape = clip_tokens(replay / "device/covered-audio.log")
    if tape != clip_tokens(replay / "device/stock-audio.log"):
        raise ValueError("Covered Head changed the fixture token sequence")

    artifact = load(stock_fixture / "artifact.json")
    expected_text = (stock_fixture / "expected.txt").read_bytes()
    if (hashlib.sha256(packet).hexdigest() != artifact["fixture_sha256"]
            or hashlib.sha256(expected_text).hexdigest() != artifact["response_sha256"]):
        raise ValueError("Original APK fixture differs from its recorded digests")
    inventory = (stock_fixture / "bundle-sha256.txt").read_text(encoding="utf-8-sig")
    original, = [line for line in inventory.splitlines() if line.endswith("/ar1-06/head.bin")]
    if original.split()[0] != stock_head:
        raise ValueError("Original APK fixture does not use the frozen stock Head")
    inventory = inventory.replace(original, original.replace(stock_head, covered_head, 1))
    manifest["models"]["06"]["bundle"]["head.bin"] = covered_head
    receipt = {key: artifact[key] for key in ("fixture_sha256", "response_sha256", "audio_seconds")}
    receipt.update(model="Qwen3-ASR 0.6B AR1-128 covered Head", head_sha256=covered_head,
                   source_stock_apk_receipt=stock_fixture.name, source_wav_sha256=wav_sha,
                   reference="Derived from identical stock and covered device runner tokens and EOS",
                   runner_tokens=tape, runner_stop="eos")
    output.mkdir(parents=True)
    (output / "artifact.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (output / "bundle-sha256.txt").write_text(inventory, encoding="utf-8")
    (output / "expected.txt").write_bytes(expected_text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "m0_archive", "replay", "stock_fixture", "packet", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    prepare(args.manifest, args.m0_archive, args.replay, args.stock_fixture, args.packet, args.output)
