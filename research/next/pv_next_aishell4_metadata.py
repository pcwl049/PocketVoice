"""Project solely timestamp and speaker metadata from the pinned AISHELL-4 deposit."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
import subprocess

from pv_next_eval import require


REPO = "AISHELL/AISHELL-4"
REVISION = "aada72727856313b19d4a030383c426364931dbf"
MIRROR = "https://hf-mirror.com"
TEST_RTTM = re.compile(r"test/TextGrid/([A-Za-z0-9_]+)\.rttm\Z")
SPEAKER = re.compile(r"[A-Za-z0-9_-]+\Z")
TIME = re.compile(r"\d{1,6}(?:\.\d{1,6})?\Z")


def fetch(url, limit):
    data = subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location", "--max-time", "25",
                           "--max-filesize", str(limit), url], stdout=subprocess.PIPE, timeout=28, check=True).stdout
    require(0 < len(data) <= limit, "Empty or oversized metadata response")
    return data


def rttm_turns(raw, meeting):
    rows = []
    for line in raw.decode("ascii").splitlines():
        fields = line.split()
        require(len(fields) == 10 and fields[:3] == ["SPEAKER", meeting, "1"]
                and fields[5:7] == fields[8:10] == ["<NA>", "<NA>"]
                and SPEAKER.fullmatch(fields[7]) and all(TIME.fullmatch(x) for x in fields[3:5]),
                f"Unexpected RTTM schema for {meeting}")
        start, duration = map(Decimal, fields[3:5])
        require(duration > 0, f"Zero RTTM duration for {meeting}")
        rows.append((start, start + duration, fields[7]))
    require(rows and len(rows) == len(set(rows)), f"Missing or duplicate RTTM rows for {meeting}")
    return rows


def count_windows(rows):
    ordered = sorted(rows)
    latest_end = Decimal(0)
    eligible = Counter()
    # Each annotated interval is eligible only if no other annotation touches its interior.
    for index, (start, end, speaker) in enumerate(ordered):
        overlap = start < latest_end or (index + 1 < len(ordered) and ordered[index + 1][0] < end)
        if not overlap and Decimal("1.5") <= end - start <= Decimal(15):
            eligible[speaker] += 1
        latest_end = max(latest_end, end)
    return eligible


def audit():
    metadata_url = f"{MIRROR}/api/datasets/{REPO}/revision/{REVISION}?blobs=true"
    catalog = json.loads(fetch(metadata_url, 4_000_000))
    require(catalog["id"] == REPO and catalog["sha"] == REVISION and not catalog["gated"] and not catalog["private"],
            "Unexpected or restricted AISHELL-4 deposit")
    files = {row["rfilename"]: row for row in catalog["siblings"]}
    test = sorted((match[1], path) for path in files if (match := TEST_RTTM.fullmatch(path)))
    test_audio = {Path(path).stem for path in files if path.startswith("test/wav/") and path.endswith(".flac")}
    require(len(test) == 20 and {meeting for meeting, _ in test} == test_audio, "Incomplete test recording pairing")

    def meeting_receipt(item):
        meeting, path = item
        declared = files[path]
        raw = fetch(f"{MIRROR}/datasets/{REPO}/raw/{REVISION}/{path}", 130_000)
        blob = sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()
        require(len(raw) == declared["size"] and blob == declared["blobId"], f"RTTM identity mismatch for {meeting}")
        rows = rttm_turns(raw, meeting)
        audio_path = f"test/wav/{meeting}.flac"
        audio = files[audio_path]["lfs"]
        textgrid = f"test/TextGrid/{meeting}.TextGrid"
        require(textgrid in files and re.fullmatch(r"[a-f0-9]{64}", audio["sha256"]),
                f"Missing source identity for {meeting}")
        return dict(meeting=meeting, rttm_path=path, rttm_bytes=len(raw), rttm_sha256=sha256(raw).hexdigest(),
                    nominal_speaker_codes=sorted({row[2] for row in rows}), timing_rows=len(rows),
                    isolated_1p5_to_15s_windows_by_code=count_windows(rows), audio_path=audio_path,
                    audio_bytes_from_catalog=audio["size"], audio_sha256_from_catalog=audio["sha256"],
                    reference_path_in_catalog=textgrid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        meetings = list(pool.map(meeting_receipt, test))
    code_occurrences = defaultdict(list)
    for row in meetings:
        for code in row["nominal_speaker_codes"]:
            code_occurrences[code].append(row["meeting"])
    return dict(scope="label-free test diarization and source directory audit",
                deposit=REPO, revision=REVISION, speaker_codes_identity_verified=False,
                publisher_archive_byte_equivalence_verified=False,
                audio_files_opened=0, reference_files_opened=0, model_runs=0, formally_admitted=0,
                catalog_rttm_by_split=dict(Counter(path.split("/", 1)[0] for path in files if path.endswith(".rttm"))),
                timing_rows=sum(row["timing_rows"] for row in meetings),
                isolated_candidate_windows=sum(sum(row["isolated_1p5_to_15s_windows_by_code"].values())
                                               for row in meetings),
                cross_meeting_code_reuse={code: ids for code, ids in code_occurrences.items() if len(ids) > 1},
                meetings=meetings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = audit()
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    print(f"{len(report['meetings'])} test meetings, {report['timing_rows']} RTTM rows, "
          f"{report['isolated_candidate_windows']} isolated window candidates")


if __name__ == "__main__":
    main()
