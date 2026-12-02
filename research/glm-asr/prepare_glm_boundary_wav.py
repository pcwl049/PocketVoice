"""Build the frozen GLM 256-slot stress fixture from two complete ASCEND recordings."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import wave
from zipfile import ZipFile


IDS = ("00420", "01055")
GAP_FRAMES = 3997
SAMPLE_RATE = 16000
FRAMES = 307200


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ascend_wavs", type=Path)
    parser.add_argument("m0_evidence", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with ZipFile(args.m0_evidence) as archive:
        manifest = json.loads(archive.read("ascend-test/manifest.json"))
        digests = json.loads(archive.read("wav-sha256.json"))
    records = {row["id"]: row for row in manifest["rows"]}
    pcm = []
    sources = []
    for sample in IDS:
        clip = records[sample]
        frame = 0
        for part in clip["segments"]:
            name = part["wav"]
            raw = (args.ascend_wavs / name).read_bytes()
            if hashlib.sha256(raw).hexdigest() != digests[name] or part["start_frame"] != frame:
                raise ValueError(f"Unexpected file content or noncontiguous split: {name}")
            count = part["end_frame"] - frame
            with wave.open(BytesIO(raw), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getnframes()) != (
                        1, 2, SAMPLE_RATE, count):
                    raise ValueError(f"Incorrect WAV format or length: {name}")
                pcm.append(audio.readframes(count))
            frame = part["end_frame"]
        sources.append(dict(id=sample, language=clip["language"], frames=frame,
                            sources={part["wav"]: digests[part["wav"]] for part in clip["segments"]}))
        if sample == IDS[0]:
            pcm.append(b"\0" * (2 * GAP_FRAMES))
    if sum(map(len, pcm)) != 2 * FRAMES:
        raise ValueError("Unexpected duration for the complete stress fixture")
    args.output.mkdir(parents=True, exist_ok=False)
    output = args.output / "ascend-00420-01055-boundary.wav"
    with wave.open(str(output), "wb") as audio:
        audio.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        audio.writeframes(b"".join(pcm))
    evidence = dict(dataset=manifest["dataset"], revision=manifest["dataset_revision"], records=sources,
                    gap_frames=GAP_FRAMES, total_frames=FRAMES, wav=output.name,
                    sha256=hashlib.sha256(output.read_bytes()).hexdigest())
    (args.output / "source.json").write_text(json.dumps(evidence, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
