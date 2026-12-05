"""Rehearse selective TAU extraction on ten provisional experimental listening clips."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from secrets import token_hex
import struct
import wave
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from pv_next_eval import require
from pv_next_tau_archive_directory import ranged
from pv_next_tau_negative_inventory import CHUNK_BYTES, RECORD, RELEASE, SCENES, fetch


LOCAL = struct.Struct("<4s5H3I2H")
SEED = "20261205"


def extract(row, archive, out):
    name = archive["name"]
    size = archive["archive_bytes"]
    boundary = size - archive["directory_bytes_read"]
    offset = row["local_header_offset"]
    compressed = row["compressed_bytes"]
    wav_bytes = row["wav_bytes"]
    require(0 <= offset < boundary and 0 < compressed <= 2_000_000 and 44 < wav_bytes <= 2_000_000,
            "TAU pilot member exceeds its bounded read budget")
    fixed = ranged(name, size, offset, LOCAL.size)
    header = LOCAL.unpack(fixed)
    name_size, extra_size = header[-2:]
    start = offset + LOCAL.size + name_size + extra_size
    require(header[0] == b"PK\x03\x04" and header[3] == row["method"] and not header[2] & 1
            and start + compressed <= boundary, "TAU local member metadata differs from its directory")
    actual = ranged(name, size, offset + LOCAL.size, name_size)
    require(actual.decode("ascii") == row["member"], "TAU local member name differs from its directory")
    packed = b"".join(ranged(name, size, start + pos, min(CHUNK_BYTES, compressed - pos))
                      for pos in range(0, compressed, CHUNK_BYTES))
    if row["method"] == ZIP_DEFLATED:
        decoder = zlib.decompressobj(-15)
        payload = decoder.decompress(packed, wav_bytes + 1)
        require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail,
                "Malformed TAU member compression")
    else:
        require(row["method"] == ZIP_STORED, "Unexpected TAU compression method")
        payload = packed
    require(len(payload) == wav_bytes and f"{zlib.crc32(payload):08x}" == row["crc32"],
            "TAU extracted WAV differs from the released directory")
    with wave.open(BytesIO(payload), "rb") as wav:
        channels, width, rate, frames = wav.getparams()[:4]
        require(channels == 1 and width in (2, 3) and frames == 10 * rate,
                "Unexpected primary-device TAU WAV geometry")
        pcm = wav.readframes(frames)
    require(len(pcm) == frames * width, "TAU audio PCM is incomplete")
    normalized = BytesIO()
    with wave.open(normalized, "wb") as wav:
        wav.setparams((channels, width, rate, frames, "NONE", "not compressed"))
        wav.writeframes(pcm)
    review = normalized.getvalue()
    filename = token_hex(10) + ".wav"
    with (out / filename).open("xb") as stream:
        stream.write(review)
    return dict(row, anonymous_wav=filename, archive_wav_sha256=sha256(payload).hexdigest(),
                anonymized_wav_sha256=sha256(review).hexdigest(), pcm_sha256=sha256(pcm).hexdigest(),
                frames=frames, sample_rate=rate, sample_width_bytes=width, channels=channels)


def select(members):
    groups = set()
    chosen = []
    for scene in sorted(SCENES):
        eligible = [row for row in members if row["scene"] == scene and row["location_group"] not in groups]
        require(eligible, f"No distinct location for TAU scene {scene}")
        item = min(eligible, key=lambda row: sha256((SEED + row["member"]).encode()).hexdigest())
        chosen.append(item)
        groups.add(item["location_group"])
    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raw = args.directory.read_bytes()
    index = json.loads(raw)
    require(index["publisher"] == RECORD and index["primary_member_count"] == len(index["members"]) == 14400
            and index["approved_exposure_seconds"] == 0, "Unexpected provisional TAU directory")
    archives = {row["name"]: row for row in index["archives"]}
    selected = select(index["members"])
    with ZipFile(BytesIO(fetch("doc"))) as archive:
        licence = archive.read(f"{RELEASE}/LICENSE")
    require(b"experimental and non-commercial" in licence, "Unexpected TAU experimental licence")
    args.out.mkdir()
    listening = args.out / "listening"
    listening.mkdir()
    (listening / "TAU-LICENSE.txt").write_bytes(licence)
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(extract, row, archives[row["archive"]], listening) for row in selected]
        clips = [job.result() for job in jobs]
    require(len({row["pcm_sha256"] for row in clips}) == len(clips), "Repeated TAU PCM in the pilot")
    receipt = dict(scope="experimental non-commercial acquisition rehearsal; independent listening pending",
                   publisher=RECORD, directory_sha256=sha256(raw).hexdigest(), selection_seed=SEED,
                   licence_sha256=sha256(licence).hexdigest(),
                   approved_exposure_seconds=0, clips=clips)
    (args.out / "source-receipts.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(dict(clips=len(clips), actual_seconds=sum(x["frames"]/x["sample_rate"] for x in clips),
                          approved_exposure_seconds=0)))


if __name__ == "__main__":
    main()
