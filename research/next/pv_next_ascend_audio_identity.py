"""Check exact ASCEND WAV and PCM identity without reading transcripts."""
import argparse
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
import wave

from pv_next_ascend_packet import REVISION, TEST_SHA, TRAIN_SHA, VALIDATION_SHA, source_keys
from pv_next_eval import parse_jsonl, require


IDENTITY_FIELDS = ("id", "path", "language", "original_speaker_id", "session_id", "audio.bytes")
ANCHOR_SAMPLES = 8000
ANCHOR_BYTES = ANCHOR_SAMPLES * 2
FROZEN_MEMBERSHIP_SHA = "aa958ed7ec556c98b0d0365e6c2be438b455776d50ecf28c6025dee89b75897b"
DEVELOPMENT_MANIFEST_SHA = "50f2fc12c9de1cf9b74c094e5c1e59542f431d278b2829b86c518ce8bd763292"


def audio_identity(data):
    require(isinstance(data, bytes), "Publisher row has no embedded audio")
    with wave.open(BytesIO(data), "rb") as wav:
        require((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
                and wav.getnframes() > 0, "Expected nonempty 16 kHz mono PCM16 ASCEND audio")
        samples = wav.getnframes()
        pcm = wav.readframes(samples)
    require(len(pcm) == samples * 2, "Truncated ASCEND PCM")
    return dict(wav_sha256=sha256(data).hexdigest(), pcm_sha256=sha256(pcm).hexdigest(), samples=samples), pcm


def project(path, expected_sha, expected_rows, membership=None, observe_pcm=None):
    import pyarrow.parquet as parquet

    identities = []
    row_index = 0
    with path.open("rb") as source:
        require(file_digest(source, "sha256").hexdigest() == expected_sha,
                f"Publisher Parquet identity changed: {path.name}")
        source.seek(0)
        with parquet.ParquetFile(source, pre_buffer=False) as reader:
            require(reader.metadata.num_rows == expected_rows, "Unexpected publisher row count")
            for batch in reader.iter_batches(batch_size=32, columns=IDENTITY_FIELDS, use_threads=False):
                for row in batch.to_pylist():
                    selected = membership.get(row_index) if membership is not None else None
                    if selected is not None or membership is None:
                        basename, prefix, (speaker, session) = source_keys(row)
                        if selected is not None:
                            require(row["language"] == "mixed" and selected == dict(
                                row_index=row_index, source_basename=basename, technical_prefix=prefix,
                                speaker_code=speaker, session_code=session)
                                and row["original_speaker_id"] == speaker and row["session_id"] == session,
                                "Candidate row identity differs from the frozen membership")
                        identity, pcm = audio_identity(row["audio"]["bytes"])
                        if observe_pcm is not None:
                            observe_pcm(row_index, pcm)
                        identities.append(dict(id=row["id"], row_index=row_index, basename=basename, **identity))
                    row_index += 1
    require(row_index == expected_rows and len(identities) == (len(membership) if membership is not None else expected_rows),
            "Audio identity projection missed selected inputs")
    return identities


def active_anchors(pcm):
    last = len(pcm) - ANCHOR_BYTES
    if last < 0:
        return ()
    starts = sorted({*range(0, last + 1, ANCHOR_BYTES), last})
    anchors = ((start // 2, pcm[start:start + ANCHOR_BYTES]) for start in starts)
    return tuple((offset, anchor) for offset, anchor in anchors if anchor != anchor[:2] * ANCHOR_SAMPLES)


def aligned_offset(pcm, anchor):
    start = pcm.find(anchor)
    while start >= 0 and start % 2:
        start = pcm.find(anchor, start + 1)
    return start // 2 if start >= 0 else None


def shared_spans(pcm, anchors, matched, source_index, *, within_candidate=False):
    for index, chunks in anchors.items():
        if index in matched or (within_candidate and index == source_index):
            continue
        for candidate_offset, chunk in chunks:
            source_offset = aligned_offset(pcm, chunk)
            if source_offset is not None:
                matched[index] = dict(source_row=source_index, source_offset_samples=source_offset,
                                      candidate_offset_samples=candidate_offset)
                break


def jsonl_snapshot(path):
    raw = path.read_bytes()
    records = list(parse_jsonl((line.decode("utf-8") for line in raw.splitlines()), path.name))
    return records, sha256(raw).hexdigest()


def audit(args):
    intake = json.loads(args.intake.read_text(encoding="utf-8"))
    members, actual = jsonl_snapshot(args.membership)
    membership = {row["row_index"]: row for row in members}
    require(intake["revision"] == REVISION and intake["membership_sha256"] == actual == FROZEN_MEMBERSHIP_SHA
            and len(membership) == len(members) == 300, "Frozen ASCEND membership changed")
    anchors = {}
    candidate_pcm = {}

    def keep_anchors(index, pcm):
        anchors[index] = active_anchors(pcm)
        candidate_pcm[index] = pcm

    training = project(args.train_first, TRAIN_SHA, 3290, membership,
                       observe_pcm=keep_anchors if args.check_shared_spans else None)
    span_matches = {"validation": {}, "historical_test": {}, "within_candidate": {}}
    groups = {}
    for scope, path, identity, count in (("validation", args.validation, VALIDATION_SHA, 1130),
                                         ("historical_test", args.test, TEST_SHA, 1315)):
        matched = span_matches[scope]
        groups[scope] = project(path, identity, count,
                                observe_pcm=(lambda index, pcm: shared_spans(pcm, anchors, matched, index))
                                if args.check_shared_spans else None)
    for index, pcm in candidate_pcm.items():
        shared_spans(pcm, anchors, span_matches["within_candidate"], index, within_candidate=True)
    validation, historical_test = groups["validation"], groups["historical_test"]
    validation_by_id = {row["id"]: row for row in validation}
    used_validation, checked_development_sha = jsonl_snapshot(args.used_validation)
    require(checked_development_sha == DEVELOPMENT_MANIFEST_SHA and len(used_validation) == 48
            and len({record["id"] for record in used_validation}) == 48 and len(validation_by_id) == len(validation),
            "Unexpected prior validation coverage")
    for observed in used_validation:
        archived = validation_by_id[observed["id"]]
        require(Path(observed["source_file"]).name == archived["basename"]
                and all(observed[key] == archived[key] for key in ("wav_sha256", "pcm_sha256")),
                "A prior development clip differs from the published validation audio")

    matches = {}
    quarantined = set()
    for identity in ("wav_sha256", "pcm_sha256"):
        counts = {}
        for scope, history in groups.items():
            observed = {row[identity] for row in history}
            overlap = {row["row_index"] for row in training if row[identity] in observed}
            quarantined.update(overlap)
            counts[scope] = len(overlap)
        bins = {}
        for row in training:
            bins.setdefault(row[identity], []).append(row["row_index"])
        duplicates = {idx for same in bins.values() if len(same) > 1 for idx in same}
        quarantined.update(duplicates)
        counts["within_candidate"] = len(duplicates)
        matches[identity] = counts
    quarantined.update(*span_matches.values())
    quarantined.update(row["source_row"] for row in span_matches["within_candidate"].values())
    spans = None
    if args.check_shared_spans:
        spans = dict(anchor_samples=ANCHOR_SAMPLES, stride_samples=ANCHOR_SAMPLES, tail_anchor=True,
                     candidates_with_active_anchors=sum(bool(chunks) for chunks in anchors.values()),
                     matches=span_matches)
    return dict(scope="ASCEND exact WAV, PCM and optional shared-span fingerprints", revision=REVISION,
                train_object_sha256=TRAIN_SHA, validation_object_sha256=VALIDATION_SHA, test_object_sha256=TEST_SHA,
                membership_sha256=actual, checked_development_manifest_sha256=checked_development_sha,
                prior_validation_members=len(used_validation), full_validation_members=len(validation),
                historical_test_members=len(historical_test), candidate_members=len(training),
                audio_identity_collisions=matches, shared_pcm_spans=spans, quarantined_row_indexes=sorted(quarantined),
                transcript_columns_read=0, model_runs=0, admitted_dcore_rows=0, candidate_audio_identities=training)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("train-first", "validation", "test", "membership", "intake", "used-validation"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--check-shared-spans", action="store_true", help="Compare sample-aligned active PCM anchors")
    print(json.dumps(audit(parser.parse_args()), sort_keys=True))


if __name__ == "__main__":
    main()
