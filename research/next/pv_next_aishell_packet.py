"""Inventory the quarantined AISHELL-1 test mirror without retrieving speech or labels."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from urllib.request import urlopen

from pv_next_eval import load_jsonl, require, valid_hash


REVISION = "2724409d538167445e43ebf846990319f12a1cbf"
PREFIX = "data_aishell/wav/test"
TREE = f"https://hf-mirror.com/api/datasets/shenyunhang/AISHELL-1/tree/{REVISION}/{PREFIX}"
SPEAKER = re.compile(r"S[0-9]{4}\Z")
SEED = 20261203


def fetch_tree(path):
    with urlopen(TREE + path, timeout=18) as stream:
        require(not stream.headers.get("Link"), "Unexpected additional tree page")
        payload = stream.read(1_000_001)
    require(len(payload) <= 1_000_000, "Tree metadata exceeds expected size")
    result = json.loads(payload)
    require(isinstance(result, list) and result, "Missing mirror tree metadata")
    return result


def inventory():
    groups = {}
    for entry in fetch_tree(""):
        path = entry["path"]
        speaker = path.removeprefix(PREFIX + "/")
        require(entry["type"] == "directory" and SPEAKER.fullmatch(speaker) and speaker not in groups,
                "Unexpected test speaker folder")
        groups[speaker] = []
    require(len(groups) == 20, "Unexpected count of publisher test speakers")
    ordered = sorted(groups)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trees = list(pool.map(fetch_tree, ["/" + speaker for speaker in ordered]))
    used = set()
    for speaker, tree in zip(ordered, trees, strict=True):
        records = groups[speaker]
        path_pattern = re.compile(rf"{re.escape(PREFIX)}/{speaker}/(BAC009{speaker}W[0-9]{{4}})\.wav\Z")
        for entry in tree:
            match = path_pattern.fullmatch(entry["path"])
            declared = entry["lfs"]
            require(entry["type"] == "file" and match and valid_hash(declared["oid"])
                    and type(entry["size"]) is int and entry["size"] == declared["size"] > 0
                    and declared["oid"] not in used, "Invalid or duplicate source object declaration")
            used.add(declared["oid"])
            records.append(dict(utterance_id=f"aishell_1:utterance:{match[1]}",
                                speaker_id=f"aishell_1:speaker:{speaker}", member=entry["path"],
                                upstream_audio_sha256=declared["oid"], member_bytes=entry["size"]))
        require(len({row["utterance_id"] for row in records}) == len(records) >= 25,
                "Duplicate IDs or insufficient inventory in a test speaker folder")
    require(sum(map(len, groups.values())) == 7176, "Unexpected publisher test utterance count")
    return groups, used


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--used-manifest", type=Path, action="append", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    historical_readers, historical_audio = set(), set()
    for path in args.used_manifest:
        for row in load_jsonl(path):
            if row["dataset_name"] == "aishell_1":
                require(isinstance(row["true_speaker_id"], str) and valid_hash(row["audio_sha256"]),
                        "Cannot resolve checked AISHELL usage identity")
                historical_readers.add(row["true_speaker_id"])
                historical_audio.add(row["audio_sha256"])
    require(historical_readers and historical_audio, "Supply previously used AISHELL family data")
    groups, hashes = inventory()
    speaker_overlap = historical_readers.intersection(f"aishell_1:speaker:{speaker}" for speaker in groups)
    require(not speaker_overlap and not historical_audio.intersection(hashes),
            "Test member shares a speaker or declared object identity with the supplied usage")
    quarantined = []
    for rows in groups.values():
        ordered = sorted(rows, key=lambda row: sha256(f"{SEED}:{row['member']}".encode()).hexdigest())
        quarantined.extend(ordered[:25])
    require(len(quarantined) == 500, "Unexpected count of the historical Mandarin sample")
    args.out.mkdir()
    membership = args.out / "mandarin-quarantined-membership.jsonl"
    with membership.open("x", encoding="utf-8") as stream:
        for row in quarantined:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
    with membership.open("rb") as stream:
        member_digest = file_digest(stream, "sha256").hexdigest()
    report = dict(
        status="historical_test_excluded_from_confirmation",
        mirror_revision=REVISION, tree_url=TREE, listed_test_members=len(hashes), listed_test_speakers=len(groups),
        checked_historical_speakers=len(historical_readers), checked_historical_audio=len(historical_audio),
        known_shared_speakers=0, known_shared_object_digests=0, quarantined_members=len(quarantined),
        provisional_members=0, historical_scoring_commit="3c3cb61d14948c24fd078871c561c0b7496cc4bf",
        audio_downloaded=0, reference_downloaded=0, membership_sha256=member_digest,
    )
    with (args.out / "receipt.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
