"""Prepare mixed-speech metadata for a steward, without opening the audio or text columns."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re

from pv_next_eval import load_jsonl, require


REVISION = "737e9800ae31be9932ba8464c80366559bd28424"
TRAIN_SHA = "3d66ba76f324e0711b779cfb01ee4e772a24a929e1d77a2063cde0506f75976f"
VALIDATION_SHA = "3bdec53d2abfd3dd4f0d86a6df4e27e60f20660edc9b66055ae0ef8ec05cf7e2"
TEST_SHA = "a4c81d2b5ed6124f052089a695972808c16e0ce0c365ec9773c5d1a8fcf043a7"
FIELDS = ("id", "path", "language", "original_speaker_id", "session_id")
SOURCE_NAME = re.compile(r"(ses(\d+)_spk(\d+)_.+)_\d+(?:\.\d+)?_\d+(?:\.\d+)?\.wav\Z")
SEED = 20261203


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def metadata_rows(path, expected):
    import pyarrow.parquet as parquet

    require(digest(path) == expected, f"Unexpected published object: {path.name}")
    with parquet.ParquetFile(path, pre_buffer=False) as reader:
        return reader.read(columns=FIELDS, use_threads=False).to_pylist()


def recorded_group(row):
    speaker, session = row["original_speaker_id"], row["session_id"]
    require(type(speaker) is int and type(session) is int, "Invalid speaker or session metadata")
    return speaker, session


def source_keys(row):
    basename = Path(row["path"]).name
    match = SOURCE_NAME.fullmatch(basename)
    require(match is not None, "Clip name lacks the required source markers")
    prefix, session, speaker = match.groups()
    return basename, prefix, (int(speaker), int(session))


def prepare(training, known):
    name_counts = Counter(source_keys(row)[0] for row in training)
    used_names, prior_speakers = set(), set()
    for row in known:
        basename, _, (speaker, _) = source_keys(row)
        used_names.add(basename)
        prior_speakers.update((speaker, recorded_group(row)[0]))
    mappings = Counter()
    conflicts = set()
    for row in training:
        _, _, (source_speaker, source_session) = source_keys(row)
        speaker, session = recorded_group(row)
        require(session == source_session, "Source session differs from metadata")
        mappings[speaker, source_speaker] += 1
        if speaker != source_speaker:
            conflicts.update((speaker, source_speaker))
    excluded = prior_speakers | conflicts
    by_speaker = defaultdict(list)
    for index, row in enumerate(training):
        basename, prefix, (speaker, session) = source_keys(row)
        if (row["language"] == "mixed" and (speaker, session) == recorded_group(row)
                and speaker not in excluded and name_counts[basename] == 1 and basename not in used_names):
            key = hashlib.sha256(f"{SEED}:{basename}".encode()).hexdigest()
            by_speaker[speaker].append((key, dict(row_index=index, source_basename=basename,
                                                 technical_prefix=prefix, speaker_code=speaker, session_code=session)))
    representative = {}
    for speaker, members in by_speaker.items():
        seen = set()
        representative[speaker] = []
        for _, row in sorted(members, key=lambda member: member[0]):
            if row["technical_prefix"] not in seen:
                representative[speaker].append(row)
                seen.add(row["technical_prefix"])
    selected = []
    for rank in range(max(map(len, representative.values()), default=0)):
        for speaker in sorted(representative):
            if rank < len(representative[speaker]):
                selected.append(representative[speaker][rank])
                if len(selected) == 300:
                    break
        if len(selected) == 300:
            break
    return selected, mappings, conflicts, by_speaker, representative


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("train-first", "validation", "test", "history", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    training = metadata_rows(args.train_first, TRAIN_SHA)
    dev = metadata_rows(args.validation, VALIDATION_SHA)
    test = metadata_rows(args.test, TEST_SHA)
    historic = list(load_jsonl(args.history))
    require((len(training), len(dev), len(test), len(historic)) == (3290, 1130, 1315, 1315),
            "Unexpected source projection sizes")
    require({(row["id"], recorded_group(row)) for row in test}
            == {(row["id"], recorded_group(row)) for row in historic}, "Previous test inventory differs")
    selected, mappings, conflicts, available, representative = prepare(training, dev + test)
    args.out.mkdir()
    membership = args.out / "mixed-provisional-membership.jsonl"
    with membership.open("x", encoding="utf-8") as stream:
        for row in selected:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
    per_reader = Counter(row["speaker_code"] for row in selected)
    report = dict(
        scope="published ASCEND train shard 0 of 3, metadata only",
        revision=REVISION, train_object_sha256=TRAIN_SHA, projection=FIELDS,
        recorded_to_filename_mapping=[dict(recorded_speaker=k[0], filename_speaker=k[1], rows=value)
                                      for k, value in sorted(mappings.items())],
        conflicting_codes=len(conflicts), compatible_mixed_rows=sum(map(len, available.values())),
        unique_technical_prefix_candidates=sum(map(len, representative.values())),
        provisional_members=len(selected), provisional_nominal_speakers=len(per_reader),
        provisional_members_per_speaker=sorted(per_reader.values()),
        membership_sha256=digest(membership), admitted_dcore_rows=0,
    )
    with (args.out / "receipt.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
