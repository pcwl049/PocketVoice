"""Inventory the official English holdout without extracting speech or transcripts."""
import argparse
from collections import defaultdict
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import tarfile

from pv_next_eval import load_jsonl, require


ARCHIVE_BYTES = 346663984
ARCHIVE_SHA256 = "39fde525e59672dc6d1551919b1478f724438a95aa55f874b576be21967e6c23"
LICENSE_SHA256 = "908b0b565ae9bf61b7b41447cb0b83564f320375723bcc884ec30e5537a0d5dc"
FLAC_NAME = re.compile(r"([0-9]+)/([0-9]+)/([0-9]+-[0-9]+-[0-9]+)\.flac\Z")
UTTERANCE = re.compile(r"([0-9]+)-([0-9]+)-[0-9]+\Z")
SEED = 20261203


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def inventory(path):
    require(path.stat().st_size == ARCHIVE_BYTES and digest(path) == ARCHIVE_SHA256,
            "Archive does not match official SLR12 test-clean bytes")
    files, license_text = {}, None
    prefix = "LibriSpeech/test-clean/"
    with tarfile.open(path, mode="r|gz") as archive:
        for member in archive:
            if member.name == "LibriSpeech/LICENSE.TXT":
                require(license_text is None and member.isfile() and 0 < member.size < 64_000,
                        "Missing or invalid publisher license entry")
                with archive.extractfile(member) as stream:
                    license_text = stream.read()
                continue
            match = FLAC_NAME.fullmatch(member.name.removeprefix(prefix)) if member.name.startswith(prefix) else None
            if match is None:
                continue
            reader, chapter, uid = match.groups()
            require(uid not in files and uid.startswith(f"{reader}-{chapter}-") and member.isfile()
                    and member.size > 0, "Invalid official test-clean file or duplicate clip")
            files[uid] = dict(utterance_id=f"librispeech:utterance:{uid}", reader_id=f"librispeech:reader:{reader}",
                              chapter_id=chapter, member=member.name, member_bytes=member.size)
    require(license_text is not None and sha256(license_text).hexdigest() == LICENSE_SHA256,
            "Unexpected publisher license file")
    readers = {row["reader_id"] for row in files.values()}
    require(len(files) == 2620 and len(readers) == 40, "Unexpected publisher split inventory")
    return files, readers, license_text


def used_utterances(manifests, timelines):
    known = set()
    for rows in manifests:
        for row in rows:
            if row["dataset_name"] != "librispeech":
                continue
            uid = row["utterance_id"].rsplit(":", 1)[-1]
            match = UTTERANCE.fullmatch(uid)
            require(match is not None, "Cannot resolve a historical LibriSpeech utterance to its reader")
            known.add(uid)
    for data in timelines:
        for row in data["blocks"]:
            sources = [row["source"]] if "source" in row else [clip["source_member"] for clip in row["clips"]]
            for lineage in sources:
                if not lineage.startswith("LibriSpeech/"):
                    continue
                uid = Path(lineage).stem
                match = UTTERANCE.fullmatch(uid)
                require(match is not None, "Cannot resolve historical replay lineage to its reader")
                known.add(uid)
    require(known, "No historical reader inventory was examined")
    return known


def select(files):
    by_reader = defaultdict(list)
    for uid, record in files.items():
        by_reader[record["reader_id"]].append((sha256(f"{SEED}:{uid}".encode()).hexdigest(), record))
    require(all(len(values) >= 5 for values in by_reader.values()), "Some readers cannot supply the fixed sample")
    return [row for reader in sorted(by_reader) for _, row in sorted(by_reader[reader])[:5]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--used-manifest", type=Path, action="append", required=True)
    parser.add_argument("--used-timeline", type=Path, action="append", default=[])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    files, readers, license_text = inventory(args.archive)
    known = used_utterances((load_jsonl(path) for path in args.used_manifest),
                            (json.loads(path.read_text(encoding="utf-8-sig")) for path in args.used_timeline))
    historical = {"librispeech:reader:" + uid.split("-", 1)[0] for uid in known}
    require(not historical.intersection(readers), "Reader overlap with supplied comparison history")
    chosen = select(files)
    require(len(chosen) == 200, "Unexpected staged holdout size")
    args.out.mkdir()
    with (args.out / "english-provisional-membership.jsonl").open("x", encoding="utf-8") as stream:
        for row in chosen:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
    (args.out / "LICENSE.TXT").write_bytes(license_text)
    report = dict(status="source_staged_pending_independent_custody", archive_sha256=ARCHIVE_SHA256,
                  archive_bytes=ARCHIVE_BYTES, license_sha256=LICENSE_SHA256, license="CC BY 4.0",
                  available_utterances=len(files), test_readers=len(readers), historical_readers=len(historical),
                  reader_intersection=0, staged_utterances=len(chosen), staged_readers=len(readers), seed=SEED,
                  audio_decoded=0, transcript_members_opened=0,
                  membership_sha256=digest(args.out / "english-provisional-membership.jsonl"))
    with (args.out / "receipt.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
