"""Prepare nonoverlapping 1× windows from the fixed R10 development replay."""
import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import wave

from pv_next_eval import require


RATE = 16000
TOTAL_SAMPLES = 60 * 60 * RATE
PADDING = 5600
MINIMUM = 4800
CAPACITY = 128000


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def plan_windows(lines, limit):
    union = []
    previous_start = -1
    covered = False
    for line in lines:
        label, start_text, count_text = line.split()
        start, count = int(start_text), int(count_text)
        if label == "coverage":
            require(not covered and start == TOTAL_SAMPLES and 0 < count <= start,
                    "Invalid coverage footer in the full-hour FireRed ledger")
            covered = True
            continue
        require(not covered and label == "segment" and previous_start <= start and
                0 <= start < start + count <= TOTAL_SAMPLES,
                "Unexpected input in the full-hour FireRed segment ledger")
        previous_start = start
        if start >= limit:
            continue
        begin, end = max(0, start - PADDING), min(limit, start + count + PADDING)
        if union and begin <= union[-1][1]:
            union[-1][1] = max(union[-1][1], end)
        else:
            union.append([begin, end])

    windows = []
    for begin, end in union:
        length = end - begin
        pieces = (length + CAPACITY - 1) // CAPACITY
        require(pieces and length // pieces >= MINIMUM, "Window cannot meet the minimum request size")
        windows.extend((begin + i * length // pieces, begin + (i + 1) * length // pieces)
                       for i in range(pieces))
    require(covered and windows, "No replay windows or missing coverage footer")
    return windows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--minutes", type=int, choices=(1, 30, 60), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    wav = args.source_dir / "annotated-two-meeting-60min.wav"
    source = args.source_dir / "full-hour-vad-stdout.log"
    replay_index = json.loads((args.source_dir / "ordinary-pair-replay-manifest.json").read_text())
    vad_index = json.loads((args.source_dir / "fire-red-full-hour.json").read_text())
    ledger = source.read_bytes()
    ledger_sha = sha256(ledger).hexdigest()
    wav_sha = digest(wav)
    require(replay_index["wav_sha256"] == wav_sha == vad_index["wav_sha256"]
            and vad_index["windows_sha256"] == ledger_sha, "R10 source WAV or VAD ledger identity changed")
    limit = args.minutes * 60 * RATE
    windows = plan_windows(ledger.decode().splitlines(), limit)
    args.out.mkdir()
    pcm_path = args.out / "input.s16le"
    with wave.open(str(wav), "rb") as original, pcm_path.open("xb") as pcm:
        require(original.getparams()[:4] == (1, 2, RATE, TOTAL_SAMPLES), "Unexpected R10 audio format")
        for _ in range(args.minutes * 60):
            data = original.readframes(RATE)
            require(len(data) == RATE * 2, "Unexpected end of R10 PCM")
            pcm.write(data)
    plan_path = args.out / "windows.txt"
    with plan_path.open("x") as stream:
        stream.write(f"{limit}\n")
        stream.writelines(f"{begin} {end}\n" for begin, end in windows)
    report = dict(scope="direct_engine_development_replay", source_wav_sha256=wav_sha,
                  vad_ledger_sha256=ledger_sha, input_sha256=digest(pcm_path), plan_sha256=digest(plan_path),
                  samples=limit, request_count=len(windows), dispatched_samples=sum(end - begin for begin, end in windows),
                  first_start_sample=windows[0][0], final_end_sample=windows[-1][1], capacity=CAPACITY)
    (args.out / "plan.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
