"""Import only the pinned OpenSLR SLR12 dev-clean archive for R01 development.

Offline and stdlib-only. Requires a steward-approved JSON rights receipt (see
validate_receipt). Store the output under authorized local development storage.
The scored original is the official FLAC utterance; no parent waveform or
verified recording session/date is available. Tar metadata dates are unused.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tarfile

from pv_next_eval import clean, duplicate_keys, invalid_constant, require, validate_manifest

SOURCE = "librispeech"
SPLIT = "dev-clean"
ARCHIVE = "dev-clean.tar.gz"
BASE_URL = "https://www.openslr.org/12"
ARCHIVE_URL = "https://www.openslr.org/resources/12/" + ARCHIVE
# Published archive SHA-256 pinned by TorchAudio's librispeech.py _CHECKSUMS.
CHECKSUM_SOURCE = "https://github.com/pytorch/audio/blob/main/src/torchaudio/datasets/librispeech.py"
SHA256 = "76f87d090650617fca0cac8f88b9416e0ebf80350acb97b343a85fa903728ab3"
SIZE = 337_926_286
REVISION = "SLR12-dev-clean-sha256:" + SHA256
LICENSE = "CC-BY-4.0"
LICENSE_PATH = "LibriSpeech/LICENSE.TXT"
META = {"LICENSE.TXT", "SPEAKERS.TXT", "CHAPTERS.TXT", "BOOKS.TXT", "README.TXT"}
PLAN = Path(__file__).with_name("configs") / "data_acquisition_plan.json"
PREFIX = ("LibriSpeech", SPLIT)
POS_ID = re.compile(r"[1-9][0-9]*")
UTTERANCE = re.compile(r"([1-9][0-9]*)-([1-9][0-9]*)-([0-9]{4,})")
MAX_MEMBER_BYTES = 32 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_file(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=duplicate_keys,
                      parse_constant=invalid_constant)


def validate_receipt(receipt, license_sha256):
    """Bind prior steward approval to one source, release, license and purpose."""
    expected = {
        "schema_version": 1,
        "dataset_name": SOURCE,
        "upstream_revision": REVISION,
        "archive_name": ARCHIVE,
        "archive_sha256": SHA256,
        "license_id": LICENSE,
        "license_sha256": license_sha256,
        "purpose": "internal_development_eval",
        "decision": "approved",
        "scope": "local_D-dev_only",
    }
    require(isinstance(receipt, dict) and type(receipt.get("schema_version")) is int
            and all(receipt.get(k) == v for k, v in expected.items()),
            "rights receipt does not approve this exact archive/license for local D-dev")
    for key in ("approver", "checked_date", "attribution"):
        require(clean(receipt.get(key)), f"rights receipt requires {key}")
    checked = dt.date.fromisoformat(receipt["checked_date"])
    require(checked.isoformat() == receipt["checked_date"] and checked <= dt.datetime.now(dt.timezone.utc).date(),
            "rights checked_date must be a non-future YYYY-MM-DD")


def verified_archive(handle, path):
    require(path.name == ARCHIVE, f"only {ARCHIVE} is accepted")
    require(os.fstat(handle.fileno()).st_size == SIZE, "unexpected archive size")
    require(hashlib.file_digest(handle, "sha256").hexdigest() == SHA256, "archive SHA-256 mismatch")
    handle.seek(0)


def member_parts(member):
    # TarInfo may already normalize the trailing slash of directory entries.
    # Nothing is passed to tarfile.extract; even metadata is read by handle.
    name = member.name.rstrip("/") if member.isdir() else member.name
    parts = tuple(name.split("/"))
    require(all(p and p not in {".", ".."} for p in parts)
            and not any(c in name for c in "\\:\0"), f"unsafe archive path: {member.name!r}")
    require(member.type in {tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE} and member.sparse is None,
            f"unsupported archive member type: {member.name!r}")
    if member.isdir():
        require(parts == PREFIX[:len(parts)]
                or (parts[:2] == PREFIX and 3 <= len(parts) <= 4
                    and all(POS_ID.fullmatch(p) for p in parts[2:])),
                f"unexpected directory or source split: {name}")
    elif len(parts) == 2 and parts[0] == PREFIX[0] and parts[1] in META:
        pass
    else:
        require(len(parts) == 5 and parts[:2] == PREFIX and
                all(POS_ID.fullmatch(p) for p in parts[2:4]),
                f"unexpected file or source split: {name}")
        reader, chapter, leaf = parts[2:]
        if leaf != f"{reader}-{chapter}.trans.txt":
            match = UTTERANCE.fullmatch(leaf.removesuffix(".flac"))
            require(leaf.endswith(".flac") and match is not None and match.groups()[:2] == (reader, chapter),
                    f"audio filename does not match its reader/chapter: {name}")
    require(0 <= member.size <= MAX_MEMBER_BYTES and (not member.isdir() or member.size == 0),
            f"unexpected member size: {name}")
    return parts


def member_data(archive, member):
    stream = archive.extractfile(member)
    require(stream is not None, f"unreadable member: {member.name}")
    with stream:
        data = stream.read()
    require(len(data) == member.size and data, f"empty or truncated member: {member.name}")
    return data


def flac_stream_info(data):
    require(len(data) > 42 and data[:4] == b"fLaC" and data[4] & 0x7F == 0
            and data[5:8] == b"\x00\x00\x22", "missing or malformed FLAC STREAMINFO")
    packed = int.from_bytes(data[18:26], "big")
    hz, channels, bits, samples = (packed >> 44, ((packed >> 41) & 7) + 1,
                                    ((packed >> 36) & 31) + 1, packed & ((1 << 36) - 1))
    require((hz, channels, bits) == (16000, 1, 16) and samples > 0,
            "expected nonempty 16 kHz mono 16-bit LibriSpeech FLAC")
    return hz, channels, samples


def read_refs(data, reader, chapter):
    refs = {}
    for line in data.decode("utf-8").splitlines():
        uid, sep, ref = line.partition(" ")
        match = UTTERANCE.fullmatch(uid)
        require(match is not None and match.groups()[:2] == (reader, chapter)
                and sep and clean(ref) and uid not in refs, f"invalid transcript row: {uid!r}")
        refs[uid] = ref
    require(refs, "empty chapter transcript")
    return refs


def known_readers(data):
    readers = {}
    for line in data.decode("utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith(";"):
            continue
        fields = [f.strip() for f in line.split("|", 4)]
        require(len(fields) == 5 and POS_ID.fullmatch(fields[0]) and fields[0] not in readers,
                "invalid SPEAKERS.TXT")
        readers[fields[0]] = fields[2]
    return readers


def index_archive(handle):
    seen, audio, refs, meta = set(), {}, {}, {}
    with tarfile.open(fileobj=handle, mode="r|gz") as tar:
        for member in tar:
            parts = member_parts(member)
            require(parts not in seen, f"duplicate member: {member.name}")
            seen.add(parts)
            if member.isdir():
                continue
            if len(parts) == 2:
                if parts[-1] in {"LICENSE.TXT", "SPEAKERS.TXT"}:
                    meta[parts[-1]] = member_data(tar, member)
            elif parts[-1].endswith(".trans.txt"):
                new_refs = read_refs(member_data(tar, member), parts[2], parts[3])
                require(not refs.keys() & new_refs.keys(), "duplicate utterance reference")
                refs.update(new_refs)
            else:
                uid = parts[-1][:-5]
                require(uid not in audio, f"duplicate utterance audio: {uid}")
                audio[uid] = parts[2:4]
    require("LICENSE.TXT" in meta and "SPEAKERS.TXT" in meta, "missing license or reader metadata")
    require(audio and audio.keys() == refs.keys(), "official audio/reference inventory mismatch")
    readers = known_readers(meta["SPEAKERS.TXT"])
    require(all(readers.get(reader) == SPLIT for reader, _ in audio.values()),
            "reader is absent from official dev-clean speaker metadata")
    return audio, refs, meta["LICENSE.TXT"]


def selection(audio, seed, target, cap):
    require(type(seed) is int and target > 0 and cap > 0, "invalid sampling configuration")
    readers = defaultdict(list)
    for uid, (reader, _chapter) in audio.items():
        readers[reader].append(uid)

    def rank(kind, value):
        return (digest(f"{SOURCE}/{SPLIT}/{seed}/{kind}/{value}".encode("ascii")), value)

    order = sorted(readers, key=lambda reader: rank("reader", reader))
    for reader in readers:
        readers[reader].sort(key=lambda uid: rank("utterance", uid))
    # Round-robin deliberately spreads coverage across distinct readers before
    # adding repetitions, independent of chapter count and archive order.
    selected = []
    for round_number in range(cap):
        for reader in order:
            if round_number < len(readers[reader]):
                selected.append(readers[reader][round_number])
                if len(selected) == target:
                    return selected
    return selected


def selected_audio(handle, wanted):
    result = {}
    handle.seek(0)
    with tarfile.open(fileobj=handle, mode="r|gz") as tar:
        for member in tar:
            parts = member_parts(member)
            if member.isfile() and len(parts) == 5 and parts[-1].endswith(".flac"):
                uid = parts[-1][:-5]
                if uid in wanted:
                    require(uid not in result, f"duplicate selected audio: {uid}")
                    result[uid] = member_data(tar, member)
    require(result.keys() == wanted, "selected audio missing from archive")
    return result


def make_rows(chosen_audio, audio_index, refs, license_hash):
    rows, references, hashes = [], {}, set()
    for uid, audio in sorted(chosen_audio.items()):
        reader, chapter = audio_index[uid]
        hz, channels, samples = flac_stream_info(audio)
        audio_hash = digest(audio)
        require(audio_hash not in hashes, f"exact selected audio collision: {uid}")
        hashes.add(audio_hash)
        ref_path = f"references/{uid}.txt"
        ref = (refs[uid] + "\n").encode("utf-8")
        references[ref_path] = ref
        rows.append({
            "dataset_name": SOURCE, "upstream_url": ARCHIVE_URL, "upstream_revision": REVISION,
            "license_snapshot": f"{LICENSE};LICENSE.TXT;sha256:{license_hash}",
            "archive_name": ARCHIVE, "archive_sha256": SHA256, "source_split": SPLIT,
            "utterance_id": f"{SOURCE}:utterance:{uid}",
            "original_recording_id": f"{SOURCE}:recording:{uid}",
            "parent_recording_id": None, "true_speaker_id": f"{SOURCE}:reader:{reader}",
            "dialogue_pair_id": None, "chapter_id": f"{SOURCE}:chapter:{reader}:{chapter}",
            "session_id": None, "session_id_basis": None, "recorded_at": None,
            "recording_date_evidence": None,
            "audio_sha256": audio_hash, "original_audio_sha256": audio_hash,
            "audio_path": f"audio/{uid}.flac", "original_format": "flac",
            "sample_rate": hz, "channels": channels, "start_sample": 0, "end_sample": samples,
            "duration_ms": samples * 1000 / hz, "language_tags": ["en"],
            "speaking_style": "read_audiobook", "input_device": "unknown",
            "acoustic_condition": "librispeech_dev_clean_upstream_label",
            "reference_text_path": ref_path, "reference_sha256": digest(ref),
            "reference_version": REVISION, "annotation_method": "official_upstream_transcript",
            "qc_status": "archive_and_inventory_verified_no_manual_review", "research_role": "D-dev",
            "split_group_id": f"{SOURCE}:reader:{reader}", "split_hash": None,
            "adaptation_visibility": "development_eval_only", "allowed_memory_cutoff": None,
            "split": "development",
        })
    _, split_hash = validate_manifest(rows)
    for row in rows:
        row["split_hash"] = split_hash
    return rows, references, split_hash


def load_plan():
    plan = json_file(PLAN)
    source = next(s for s in plan["sources"] if s["id"] == SOURCE)
    dev = plan["groups"]["D-dev"]
    require(source["entry"] == BASE_URL and SOURCE in dev["sources"], "plan no longer admits LibriSpeech D-dev")
    return (plan["seed"], dev["targets"]["english"], dev["per_speaker_utterance_cap_initial"],
            dev["targets"]["minimum_unique_speakers_per_language_target"])


def load_bundle(archive_path, receipt):
    seed, target, cap, min_readers = load_plan()
    require(archive_path.is_file(), f"required local archive not found: {archive_path}")
    with archive_path.open("rb") as handle:
        verified_archive(handle, archive_path)
        audio, refs, license_data = index_archive(handle)
        license_hash = digest(license_data)
        validate_receipt(receipt, license_hash)
        chosen = set(selection(audio, seed, target, cap))
        extracted = selected_audio(handle, chosen)
    rows, ref_files, split_hash = make_rows(extracted, audio, refs, license_hash)
    counts = Counter(row["true_speaker_id"] for row in rows)
    report = {
        "schema_version": 1, "status": "development_only",
        "dataset_name": SOURCE, "research_role": "D-dev", "source_split": SPLIT,
        "archive_url": ARCHIVE_URL, "archive_sha256": SHA256, "checksum_source": CHECKSUM_SOURCE,
        "upstream_revision": REVISION, "license_id": LICENSE, "license_sha256": license_hash,
        "attribution": receipt["attribution"], "rights_purpose": receipt["purpose"],
        "rights_approver": receipt["approver"], "rights_checked_date": receipt["checked_date"],
        "seed": seed, "policy": "sha256_ranked_reader_round_robin_v1",
        "target_english_utterances": target, "minimum_english_readers": min_readers,
        "per_reader_cap": cap, "available_dev_clean_utterances": len(audio),
        "available_dev_clean_readers": len({reader for reader, _ in audio.values()}),
        "selected_english_utterances": len(rows), "selected_english_readers": len(counts),
        "english_utterance_shortfall": max(0, target - len(rows)),
        "english_reader_shortfall": max(0, min_readers - len(counts)),
        "utterances_by_reader": dict(sorted(counts.items())),
        "recording_date_known": 0, "session_known": 0, "split_hash": split_hash,
        "limitations": ["Published audiobook recordings, not live input or cross-day adaptation evidence",
                        "No cross-source or near-duplicate audit performed",
                        "No confirmation data accepted or selected"],
    }
    files = {f"audio/{uid}.flac": data for uid, data in extracted.items()}
    files.update(ref_files)
    files["LICENSE.TXT"] = license_data
    files["manifest.jsonl"] = "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows).encode("utf-8")
    files["report.json"] = (json.dumps(report, sort_keys=True, indent=2) + "\n").encode("utf-8")
    return files, report


def write_bundle(output, files):
    # New root required; never overwrite or derive destinations from untrusted
    # tar paths. Write the receipt report last so interrupted output is not ready.
    output.mkdir(exist_ok=False)
    for subdir in ("audio", "references"):
        (output / subdir).mkdir()
    for relative, content in files.items():
        with (output / relative).open("xb") as handle:
            handle.write(content)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path, help=f"existing pinned {ARCHIVE}")
    parser.add_argument("--rights-receipt", required=True, type=Path, help="prior steward approval JSON")
    parser.add_argument("--output-dir", required=True, type=Path, help="new authorized local directory")
    args = parser.parse_args(argv)
    try:
        files, report = load_bundle(args.archive, json_file(args.rights_receipt))
        write_bundle(args.output_dir, files)
    except (OSError, ValueError, EOFError, tarfile.TarError) as exc:
        print(f"LibriSpeech import blocked: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
