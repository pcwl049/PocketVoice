"""Audit audio identity from dev-clean and test-clean archives in order on stdin."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tarfile

from import_librispeech_dev import SHA256 as DEV_SHA256, flac_stream_info
from pv_next_ascend_audio_identity import ANCHOR_SAMPLES, active_anchors, shared_spans
from pv_next_eval import duplicate_keys, invalid_constant, require
from pv_next_librispeech_packet import (ARCHIVE_BYTES, ARCHIVE_SHA256, FLAC_NAME, LICENSE_SHA256,
                                         select, used_utterances)


DEV_BYTES = 337926286


class ArchiveStream:
    def __init__(self, stream, length):
        self.stream = stream
        self.digest = sha256()
        self.remaining = length

    def read(self, size):
        block = self.stream.read(min(size, self.remaining))
        self.digest.update(block)
        self.remaining -= len(block)
        return block


def canonical_pcm_identity(audio):
    rate, channels, samples = flac_stream_info(audio)
    decoded = subprocess.run(
        ["ffmpeg", "-v", "error", "-xerror", "-f", "flac", "-i", "pipe:0",
         "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
        input=audio, capture_output=True, check=True, timeout=30).stdout
    require(len(decoded) == channels * 2 * samples, "Decoded sample count does not match FLAC")
    return dict(audio_sha256=sha256(audio).hexdigest(), pcm_s16le_sha256=sha256(decoded).hexdigest(),
                sample_rate=rate, samples=samples), decoded


def archive_identities(stream, split, wanted, pcm=None):
    length, expected = (ARCHIVE_BYTES, ARCHIVE_SHA256) if split == "test-clean" else (DEV_BYTES, DEV_SHA256)
    source = ArchiveStream(stream, length)
    found, inventory = {}, {}
    selected_bytes = 0
    license_seen = False
    prefix = f"LibriSpeech/{split}/"
    with tarfile.open(fileobj=source, mode="r|gz") as archive:
        for member in archive:
            if member.name == "LibriSpeech/LICENSE.TXT":
                require(not license_seen and member.isfile() and 0 < member.size < 64_000,
                        "Invalid publisher license entry")
                with archive.extractfile(member) as license_file:
                    require(sha256(license_file.read()).hexdigest() == LICENSE_SHA256,
                            "Publisher license identity changed")
                license_seen = True
                continue
            if not member.name.startswith(prefix) or not member.name.endswith(".flac"):
                continue
            match = FLAC_NAME.fullmatch(member.name[len(prefix):])
            require(match is not None and member.isfile() and 0 < member.size <= 32 * 1024 * 1024,
                    "Invalid publisher FLAC member")
            reader, chapter, uid = match.groups()
            require(uid not in inventory and uid.startswith(f"{reader}-{chapter}-"),
                    "Duplicate or mislabelled publisher FLAC member")
            inventory[uid] = dict(utterance_id=f"librispeech:utterance:{uid}",
                                  reader_id=f"librispeech:reader:{reader}", chapter_id=chapter,
                                  member=member.name, member_bytes=member.size)
            if uid in wanted:
                selected_bytes += member.size
                require(selected_bytes <= length, "Selected FLAC bytes exceed the archive byte budget")
                with archive.extractfile(member) as audio:
                    found[uid] = audio.read()
    while source.read(1024 * 1024):
        pass  # Include bytes after the tar end in the compressed-archive identity.
    require(not source.remaining and source.digest.hexdigest() == expected and license_seen,
            "Publisher archive identity changed")
    require(found.keys() == wanted, "Requested utterance missing from publisher archive")
    identities = {}
    for uid, audio in found.items():
        identity, decoded = canonical_pcm_identity(audio)
        if pcm is not None:
            require(identity["sample_rate"] == 16000 and len(decoded) == 2 * identity["samples"],
                    "Shared-span audit requires 16 kHz mono PCM")
            pcm[uid] = decoded
        identities[uid] = identity
    return identities, inventory


def shared_audio(history, candidates):
    anchors = {uid: active_anchors(pcm) for uid, pcm in candidates.items()}
    historical_matches = {}
    for uid, pcm in history.items():
        shared_spans(pcm, anchors, historical_matches, uid)
    internal_matches = {}
    for uid, pcm in candidates.items():
        shared_spans(pcm, anchors, internal_matches, uid, within_candidate=True)
    quarantine = historical_matches.keys() | internal_matches.keys()
    quarantine.update(match["source_row"] for match in internal_matches.values())
    return dict(anchor_samples=ANCHOR_SAMPLES, stride_samples=ANCHOR_SAMPLES, tail_anchor=True,
                candidates_with_active_anchors=sum(bool(chunks) for chunks in anchors.values()),
                historical_matches=historical_matches, internal_matches=internal_matches,
                quarantined_utterances=sorted(quarantine))


def decode_json(text):
    return json.loads(text, object_pairs_hook=duplicate_keys, parse_constant=invalid_constant)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--used-manifest", type=Path, action="append", required=True)
    parser.add_argument("--used-timeline", type=Path, action="append", default=[])
    parser.add_argument("--membership", type=Path, required=True, help="Previously staged English test membership")
    parser.add_argument("--check-shared-spans", action="store_true", help="Check sample-aligned active PCM spans")
    args = parser.parse_args()
    logs = args.used_manifest + args.used_timeline
    require(len(set(logs)) == len(logs), "Duplicate history input path")
    inputs = {path: path.read_bytes() for path in logs}
    historical_inputs = {path.as_posix(): sha256(raw).hexdigest() for path, raw in inputs.items()}
    manifests = [[decode_json(line) for line in inputs[path].decode("utf-8").splitlines()]
                 for path in args.used_manifest]
    known = used_utterances(manifests, (decode_json(inputs[path].decode("utf-8-sig"))
                                       for path in args.used_timeline))
    membership = args.membership.read_bytes()
    staged = [decode_json(line) for line in membership.decode("utf-8").splitlines()]
    wanted = {row["utterance_id"].rsplit(":", 1)[-1] for row in staged}
    source = sys.stdin.buffer
    history_pcm = {} if args.check_shared_spans else None
    candidate_pcm = {} if args.check_shared_spans else None
    history, _ = archive_identities(source, "dev-clean", known, pcm=history_pcm)
    found, inventory = archive_identities(source, "test-clean", wanted, pcm=candidate_pcm)
    require(not source.read(1), "Extra bytes after the two publisher archives")
    require(len(inventory) == 2620 and len(staged) == 200 and staged == select(inventory),
            "Staged membership does not match the fixed publisher cohort")
    holdout_readers = {uid.split("-", 1)[0] for uid in inventory}
    history_readers = {uid.split("-", 1)[0] for uid in known}
    require(len(holdout_readers) == 40 and not holdout_readers & history_readers,
            "Publisher reader identity overlaps known history")
    for rows in manifests:
        for row in rows:
            if row["dataset_name"] == "librispeech":
                uid = row["utterance_id"].rsplit(":", 1)[-1]
                require(history[uid]["audio_sha256"] == row["audio_sha256"],
                        "Historical audio differs from the published source member")
    for key in ("audio_sha256", "pcm_s16le_sha256"):
        unique = {row[key] for row in found.values()}
        used = {row[key] for row in history.values()}
        require(len(unique) == len(found) and not unique & used, "Exact English audio identity collision")
    decoder = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True,
                             check=True, timeout=5).stdout.splitlines()[0]
    spans = shared_audio(history_pcm, candidate_pcm) if args.check_shared_spans else None
    print(json.dumps(dict(status="shared_audio_requires_quarantine" if spans and spans["quarantined_utterances"]
                          else "exact_audio_isolation_checked", archive_sha256=ARCHIVE_SHA256,
                          dev_archive_sha256=DEV_SHA256,
                          membership_sha256=sha256(membership).hexdigest(), history=historical_inputs,
                          decoder=decoder,
                          historical_utterances=len(known),
                          historical_readers=len(history_readers), holdout_utterances=len(found),
                          holdout_readers=len(holdout_readers), exact_identity_collisions=0,
                          transcript_members_opened=0, model_runs=0, formally_admitted=0,
                          identities=found, shared_pcm_spans=spans), sort_keys=True))


if __name__ == "__main__":
    main()
