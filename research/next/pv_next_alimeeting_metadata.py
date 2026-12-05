"""Audit meeting and microphone lineage from a label-free AliMeeting mirror."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha1, sha256
import json
from pathlib import Path
import re

from pv_next_aishell4_metadata import MIRROR, count_windows, fetch, rttm_turns
from pv_next_eval import require


REPO = "ggfox00000/dia-alimeeting-test"
REVISION = "cef2837c4a1a0762074522c1bbbbb90eb4d1acf5"
MEETING_ID = r"R\d{4}_M\d{4}"
FAR_RTTM = re.compile(rf"rttm/far/({MEETING_ID})_MS\d{{3}}\.rttm\Z")
NEAR_RTTM = re.compile(rf"rttm/near/({MEETING_ID})\.rttm\Z")
NEAR_AUDIO = re.compile(rf"audio/near/({MEETING_ID})_(N_SPK\d{{4}})\.wav\Z")


def audio_identity(files, path):
    row = files[path]
    audio = row["lfs"]
    require(audio["size"] == row["size"] > 0 and re.fullmatch(r"[a-f0-9]{64}", audio["sha256"]),
            "Invalid mirrored audio identity")
    return dict(path=path, bytes_from_catalog=audio["size"], sha256_from_catalog=audio["sha256"])


def load_timing(files, path):
    raw = fetch(f"{MIRROR}/datasets/{REPO}/raw/{REVISION}/{path}", 160_000)
    declared = files[path]
    blob = sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()
    require(len(raw) == declared["size"] and blob == declared["blobId"], f"RTTM identity mismatch for {path}")
    timing = rttm_turns(raw, Path(path).stem)
    return timing, dict(path=path, rows=len(timing), bytes=len(raw), sha256=sha256(raw).hexdigest())


def components(by_meeting):
    remaining = set(by_meeting)
    groups = []
    while remaining:
        connected = [min(remaining)]
        remaining.remove(connected[0])
        for meeting in connected:
            peers = {other for other in remaining if by_meeting[meeting] & by_meeting[other]}
            connected.extend(sorted(peers))
            remaining -= peers
        groups.append(sorted(connected))
    return groups


def audit():
    directory = f"{MIRROR}/api/datasets/{REPO}/revision/{REVISION}?blobs=true"
    catalog = json.loads(fetch(directory, 2_000_000))
    require(catalog["id"] == REPO and catalog["sha"] == REVISION and not catalog["gated"] and not catalog["private"],
            "Unexpected or restricted AliMeeting mirror")
    files = {row["rfilename"]: row for row in catalog["siblings"]}
    far = {match[1]: path for path in files if (match := FAR_RTTM.fullmatch(path))}
    near = {match[1]: path for path in files if (match := NEAR_RTTM.fullmatch(path))}
    headsets = defaultdict(dict)
    for path in files:
        if match := NEAR_AUDIO.fullmatch(path):
            headsets[match[1]][match[2]] = audio_identity(files, path)
    require(len(far) == 20 and far.keys() == near.keys() == headsets.keys(), "Incomplete mirrored meeting pairing")

    def meeting_receipt(meeting):
        close, close_identity = load_timing(files, near[meeting])
        array, array_identity = load_timing(files, far[meeting])
        speakers = {row[2] for row in close}
        require(speakers == {row[2] for row in array} == headsets[meeting].keys(),
                f"Headset track and RTTM speaker mismatch for {meeting}")
        shared = set(close) & set(array)
        close_only, array_only = len(close) - len(shared), len(array) - len(shared)
        return dict(meeting=meeting, nominal_speaker_codes=sorted(speakers),
                    near_rttm=close_identity, far_rttm=array_identity,
                    near_audio_tracks=headsets[meeting],
                    far_audio=audio_identity(files, f"audio/far/{Path(far[meeting]).stem}.wav"),
                    unchanged_timestamp_rows=len(shared), near_only_rows=close_only, far_only_rows=array_only,
                    shared_isolated_window_candidates=sum(count_windows(close).values())
                    if not close_only and not array_only else None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        meetings = list(pool.map(meeting_receipt, sorted(far)))
    groups = components({row["meeting"]: set(row["nominal_speaker_codes"]) for row in meetings})
    return dict(scope="label-free mirror directory and RTTM alignment",
                mirror=REPO, revision=REVISION, nominal_code_components=groups,
                speaker_identity_verified=False, upstream_byte_equivalence_verified=False,
                audio_channel_timing_verified=False, audio_files_opened=0, reference_files_opened=0,
                formally_admitted=0, meetings=meetings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = audit()
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(f"{len(report['meetings'])} metadata-paired meetings in "
          f"{len(report['nominal_code_components'])} nominal speaker groups")


if __name__ == "__main__":
    main()
