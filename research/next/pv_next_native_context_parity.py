"""Pack and score the frozen 228-utterance development context comparison."""

import argparse
from collections import Counter, defaultdict
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
import re
from statistics import median
import wave

from pv_next_ascend_packet import VALIDATION_SHA
from pv_next_eval import edits, load_jsonl, normalize, require


COHORT = Counter(mandarin=80, english=100, mixed=48)
RESULT = re.compile(r"request=(\d+) end=(\d+) ok=([01]) decode_us=(\d+)"
                    r"(?: event=(.*?) emotion=(.*?) hex=([a-f0-9]*))?\Z")


def file_sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def project_mixed(manifest, archive, out):
    import pyarrow.parquet as parquet

    entries = {row["id"]: row for row in load_jsonl(manifest)}
    require(len(entries) == 48 and file_sha(archive) == VALIDATION_SHA, "ASCEND development source changed")
    selected = []
    with parquet.ParquetFile(archive, pre_buffer=False) as source:
        for batch in source.iter_batches(batch_size=16, columns=["id", "path", "audio.bytes", "transcription"],
                                         use_threads=False):
            for item in batch.to_pylist():
                metadata = entries.pop(item["id"], None)
                if metadata is None:
                    continue
                wav = item["audio"]["bytes"]
                require(Path(item["path"]).name == metadata["source_file"]
                        and sha256(wav).hexdigest() == metadata["wav_sha256"], "ASCEND WAV changed")
                with wave.open(BytesIO(wav), "rb") as reader:
                    require(reader.getparams()[:3] == (1, 2, 16000), "ASCEND PCM format changed")
                    pcm = reader.readframes(reader.getnframes())
                require(sha256(pcm).hexdigest() == metadata["pcm_sha256"], "ASCEND PCM changed")
                selected.append(dict(id="ascend-dev:" + item["id"], speaker=str(metadata["original_speaker_id"]),
                                     reference=item["transcription"], pcm_hex=pcm.hex()))
    require(not entries, "Missing selected development recordings")
    with out.open("x", encoding="utf-8") as stream:
        for row in selected:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def prepare(aishell, librispeech, mixed, frozen, out):
    from pv_next_resampler_speech import local_speech

    rows = [*local_speech(aishell, "mandarin", "CER"), *local_speech(librispeech, "english", "WER")]
    rows.extend((row["id"], "mixed", "MER", row["speaker"], row["reference"], bytes.fromhex(row["pcm_hex"]))
                for row in load_jsonl(mixed))
    known = {row["id"]: row for row in json.loads(frozen.read_bytes())["observations"]}
    require(Counter(row[1] for row in rows) == COHORT and len(rows) == len(known)
            and known.keys() == {row[0] for row in rows}, "Frozen development cohort changed")
    clips, position = [], 0
    out.mkdir()
    with (out / "development.pcm").open("xb") as stream:
        for uid, language, metric, speaker, reference, pcm in rows:
            row = known[uid]
            samples = len(pcm) // 2
            require((row["language"], row["metric"], row["group"]) == (language, metric, speaker)
                    and 0 < samples <= 512000 and len(pcm) == 2 * samples and row["samples"] == samples
                    and row["pcm_sha256"] == sha256(pcm).hexdigest()
                    and row["reference_sha256"] == sha256(reference.encode()).hexdigest(),
                    f"Development input or reference changed: {uid}")
            stream.write(pcm)
            position += samples
            clips.append(dict(id=uid, language=language, metric=metric, speaker=speaker,
                              end=position, reference=reference, pcm_sha256=row["pcm_sha256"]))
    (out / "window-ends.txt").write_text(f"{position}\n" + "".join(f"{row['end']}\n" for row in clips),
                                         encoding="ascii")
    payload = dict(frozen_study_sha256=file_sha(frozen), sample_rate=16000, total_samples=position,
                   pcm_sha256=file_sha(out / "development.pcm"), clips=clips)
    (out / "packet.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def observe(path, clips):
    lines = path.read_text(encoding="utf-8").splitlines()
    init, = (re.fullmatch(r"backend=sensevoice_qnn init_us=(\d+)", line) for line in lines if line.startswith("backend="))
    observations = []
    require(f"complete={len(clips)}" in lines and init is not None, "The native run did not complete")
    for match, clip in zip((RESULT.fullmatch(line) for line in lines if line.startswith("request=")), clips, strict=True):
        require(match is not None and int(match[1]) == len(observations) and int(match[2]) == clip["end"]
                and (match[3] == "1") == (match[7] is not None), "Native terminal does not match the frozen request")
        text = bytes.fromhex(match[7]).decode("utf-8") if match[7] is not None else ""
        observations.append(dict(ok=match[3] == "1", decode_us=int(match[4]), event=match[5], emotion=match[6],
                                 text=text))
    return int(init[1]), observations


def compare(packet, cold, cached, out):
    clips = json.loads(packet.read_bytes())["clips"]
    arms = {name: observe(path, clips) for name, path in (("cold", cold), ("cached", cached))}
    metrics = defaultdict(Counter)
    changed = []
    for clip, a, b in zip(clips, arms["cold"][1], arms["cached"][1], strict=True):
        group = metrics[clip["language"]]
        group["clips"] += 1
        ref = normalize(clip["reference"], clip["metric"])
        group["reference_units"] += len(ref)
        for name, observed in (("cold", a), ("cached", b)):
            group[name + "_failed"] += not observed["ok"]
            group[name + "_empty"] += not observed["text"]
            group[name + "_errors"] += sum(edits(ref, normalize(observed["text"], clip["metric"])))
        keys = [key for key in ("text", "ok", "event", "emotion") if a[key] != b[key]]
        if keys:
            changed.append(dict(id=clip["id"], language=clip["language"], changed_fields=keys,
                                text_sha256=[sha256(arm["text"].encode()).hexdigest() for arm in (a, b)]))
    report = dict(scope="D-dev exact PCM context comparison on the native SenseVoice QNN shell probe",
                  input_packet_sha256=file_sha(packet), paired_clips=len(clips), language=metrics,
                  changed=changed, measured={name: dict(init_us=init, median_decode_us=median(x["decode_us"] for x in arm))
                                            for name, (init, arm) in arms.items()})
    with out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(json.dumps({key: value for key, value in report.items() if key != "changed"}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, action, options in (
        ("project-mixed", project_mixed, ("manifest", "archive", "out")),
        ("prepare", prepare, ("aishell", "librispeech", "mixed", "frozen", "out")),
        ("compare", compare, ("packet", "cold", "cached", "out")),
    ):
        command = commands.add_parser(name)
        command.set_defaults(action=action, options=options)
        for option in options:
            command.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    args.action(*(getattr(args, option) for option in args.options))


if __name__ == "__main__":
    main()
