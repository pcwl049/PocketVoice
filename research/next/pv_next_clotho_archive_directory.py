"""Bind the provisional Clotho evaluation inventory to the public 7z directory."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from zlib import crc32

from pv_next_clotho_negative_metadata import SOURCE
from pv_next_eval import require


ARCHIVE = "clotho_audio_evaluation.7z"
ARCHIVE_BYTES = 1249726503
PUBLISHED_MD5 = "4569624ccadf96223f19cb59fe4f849f"
# The pinned End Header describes one packed directory stream at this offset.
DIRECTORY_OFFSET = 1249704849
END_HEADER_OFFSET = 1249726463
END_HEADER = bytes.fromhex(
    "17 06 f0 71 fb 7c 4a 01 09 c0 6e 54 00 07 0b 01 "
    "00 01 23 03 01 01 05 5d 00 00 02 00 0c c1 92 82 0a 01 06 55 65 8b 00 00"
)


def read_range(start, size):
    end = start + size - 1
    request = Request(f"{SOURCE}/files/{ARCHIVE}?download=1", headers={"Range": f"bytes={start}-{end}"})
    with urlopen(request, timeout=25) as response:
        require(response.status == 206 and response.headers.get("Content-Range")
                == f"bytes {start}-{end}/{ARCHIVE_BYTES}", "Unexpected Clotho archive range")
        raw = response.read(size + 1)
    require(len(raw) == size, "Incomplete Clotho archive range")
    return raw


def audio_entries(listing):
    members = {}
    for paragraph in listing.strip().split("\n\n"):
        row = dict(line.split(" = ", 1) for line in paragraph.splitlines())
        path = row["Path"]
        if path == "evaluation" and row["Size"] == "0":
            continue
        match = re.fullmatch(r"evaluation/([^/\\]+\.wav)", path, flags=re.IGNORECASE)
        require(match is not None and match[1] not in members and row["Encrypted"] == "-"
                and re.fullmatch(r"[0-9A-F]{8}", row["CRC"]) and row["Block"].isdecimal(),
                "Unexpected or repeated Clotho evaluation archive member")
        size = int(row["Size"])
        require(size > 44, "Empty Clotho evaluation WAV member")
        members[match[1]] = dict(uncompressed_bytes=size, crc32=row["CRC"].lower(), block=int(row["Block"]))
    require(len(members) == 1045, "Unexpected Clotho archive directory coverage")
    return members


def audit(source, scratch):
    raw = source.read_bytes()
    inventory = json.loads(raw)
    require(inventory["dataset"] == SOURCE and inventory["evaluation_rows"] == 1045
            and inventory["candidate_count"] == len(inventory["candidates"])
            and inventory["approved_exposure_seconds"] == 0, "Unexpected provisional Clotho source inventory")
    head = read_range(0, 32)
    offset, length, end_crc = struct.unpack_from("<QQI", head, 12)
    require(head[:8] == bytes.fromhex("37 7a bc af 27 1c 00 04")
            and crc32(head[12:]) == struct.unpack_from("<I", head, 8)[0]
            and offset + len(head) == END_HEADER_OFFSET and length == len(END_HEADER),
            "Unexpected Clotho archive start header")
    end = read_range(END_HEADER_OFFSET, length)
    require(end == END_HEADER and crc32(end) == end_crc, "Unexpected Clotho archive end header")
    packed = read_range(DIRECTORY_OFFSET, END_HEADER_OFFSET - DIRECTORY_OFFSET)
    with TemporaryDirectory(dir=scratch, prefix="pv-clotho-header-") as tmp:
        archive = Path(tmp) / ARCHIVE
        with archive.open("xb") as stream:
            stream.write(head)
            stream.seek(DIRECTORY_OFFSET)
            stream.write(packed + end)
        listing = subprocess.run(["7z", "l", "-ba", "-slt", str(archive)], check=True,
                                 capture_output=True, encoding="utf-8", timeout=30).stdout
    entries = audio_entries(listing)
    selected = {}
    for row in inventory["candidates"]:
        path = row["release_member"]
        require(path not in selected and path in entries and row["per_clip_license"] == "CC0-1.0",
                "Provisional candidate is unmatched, repeated or has the wrong licence")
        selected[path] = dict(row, **entries[path])
    blocks = Counter(entry["block"] for entry in entries.values())
    group_max_bytes = {}
    for row in selected.values():
        group = row["credited_manufacturer_group"]
        if group and row["source_sample_offsets"]:
            group_max_bytes[group] = max(group_max_bytes.get(group, 0), row["uncompressed_bytes"])
    return dict(
        scope="archive directory metadata only", dataset=SOURCE, archive=ARCHIVE,
        published_archive_md5=PUBLISHED_MD5, archive_bytes=ARCHIVE_BYTES,
        ranges_read_bytes=len(head) + len(packed) + len(end),
        archive_header_bytes_sha256=sha256(head + packed + end).hexdigest(),
        source_inventory_sha256=sha256(raw).hexdigest(), wav_members=len(entries),
        members_by_compression_block=dict(blocks), matched_candidates=len(selected),
        candidate_uncompressed_bytes=sum(row["uncompressed_bytes"] for row in selected.values()),
        credited_groups_with_published_offsets=len(group_max_bytes),
        uncompressed_bytes_ceiling_one_per_credited_group_with_offsets=sum(group_max_bytes.values()),
        published_nominal_max_seconds_per_clip=30,
        nominal_seconds_ceiling_one_per_credited_group_with_offsets=30 * len(group_max_bytes),
        approved_exposure_seconds=0, candidates=list(selected.values()),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    report = audit(args.source, args.scratch)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
