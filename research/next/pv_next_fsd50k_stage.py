"""Stage a balanced pilot of provisional FSD50K audio for independent listening."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import struct
from urllib.request import Request, urlopen
import wave
from zipfile import ZIP_DEFLATED, ZIP_STORED
import zlib

from pv_next_eval import require
from pv_next_negative_eval_metadata import (
    DIRECTORY_RANGE_BYTES, EVAL_DIRECTORY, EVAL_ZIP_BYTES, FAMILIES, GROUND_TRUTH_MD5, METADATA_MD5,
    ZIP_CENTRAL, ZIP_END, get_range,
)


RECORD = "https://zenodo.org/records/4060432/files/"
VOLUMES = (("FSD50K.eval_audio.z01", 3221225472), ("FSD50K.eval_audio.zip", EVAL_ZIP_BYTES))
LOCAL_HEADER = struct.Struct("<4s5H3I2H")
PREFIX = "FSD50K.eval_audio/"
MAX_MEMBER_BYTES = 3_000_000


def catalog():
    start, length = EVAL_DIRECTORY
    footer = get_range(EVAL_ZIP_BYTES - ZIP_END.size, ZIP_END.size)
    require(ZIP_END.unpack(footer) == (b"PK\x05\x06", 1, 1, 10232, 10232, length, start, 0),
            "Unexpected FSD50K ZIP footer")
    directory = b"".join(get_range(start + i, min(DIRECTORY_RANGE_BYTES, length - i))
                         for i in range(0, length, DIRECTORY_RANGE_BYTES))
    offset = 0
    members = {}
    for _ in range(10232):
        fields = ZIP_CENTRAL.unpack_from(directory, offset)
        offset += ZIP_CENTRAL.size
        name_size, extra_size, comment_size = fields[10:13]
        name = directory[offset:offset + name_size].decode("ascii")
        offset += name_size + extra_size + comment_size
        require(fields[0] == b"PK\x01\x02" and offset <= length, "Malformed FSD50K central directory")
        if name == PREFIX:
            continue
        match = re.fullmatch(r"FSD50K\.eval_audio/([0-9]+)\.wav", name)
        require(match is not None and match[1] not in members and 44 < fields[9] < MAX_MEMBER_BYTES
                and 0 < fields[8] < MAX_MEMBER_BYTES and fields[13] in {0, 1}, "Unexpected FSD50K audio entry")
        members[match[1]] = (name, fields[4], fields[7], fields[8], fields[9], fields[13], fields[16])
    require(offset == length and len(members) == 10231, "Incomplete central directory")
    return members, sha256(directory).hexdigest()


def read_span(volume, offset, size):
    data = bytearray()
    while size:
        require(0 <= volume < len(VOLUMES), "ZIP audio span crosses the end of its archive")
        name, volume_size = VOLUMES[volume]
        take = min(size, volume_size - offset)
        require(0 <= offset < volume_size and take > 0, "ZIP audio span lies outside its archive")
        end = offset + take - 1
        req = Request(RECORD + name + "?download=1", headers={"Range": f"bytes={offset}-{end}"})
        with urlopen(req, timeout=30) as response:
            require(response.status == 206 and response.headers.get("Content-Range") ==
                    f"bytes {offset}-{end}/{volume_size}", "Unexpected FSD50K audio byte range")
            part = response.read(take + 1)
        require(len(part) == take, "Incomplete FSD50K audio byte range")
        data.extend(part)
        size -= take
        volume += 1
        offset = 0
    return bytes(data)


def stage(out, clip, candidate, member):
    name, method, crc, packed, raw_size, disk, offset = member
    header = read_span(disk, offset, LOCAL_HEADER.size)
    fields = LOCAL_HEADER.unpack(header)
    require(fields[0] == b"PK\x03\x04" and fields[3] == method and not fields[2] & 1,
            "Local ZIP header does not match the selected entry")
    name_bytes, extra_bytes = fields[-2:]
    entry = read_span(disk, offset, LOCAL_HEADER.size + name_bytes + extra_bytes + packed)
    start = LOCAL_HEADER.size + name_bytes
    require(entry[LOCAL_HEADER.size:start] == name.encode("ascii"), "Unexpected local ZIP member name")
    compressed = entry[start + extra_bytes:]
    if method == ZIP_DEFLATED:
        decoder = zlib.decompressobj(-15)
        wav = decoder.decompress(compressed, raw_size + 1)
        require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail,
                "Malformed ZIP audio compression")
    else:
        require(method == ZIP_STORED, "Unsupported ZIP audio compression")
        wav = compressed
    require(len(wav) == raw_size and zlib.crc32(wav) == crc, "FSD50K WAV differs from ZIP CRC or length")
    with wave.open(BytesIO(wav), "rb") as reader:
        frames = reader.getnframes()
        require(reader.getparams()[:3] == (1, 2, 44100) and frames > 0, "Unexpected source PCM format")
        samples = reader.readframes(frames)
    require(len(samples) == frames * 2, "Incomplete FSD50K PCM data")
    opaque = sha256(("pocketvoice-g04-fsd-review:" + clip).encode()).hexdigest()[:20]
    with (out / f"{opaque}.wav").open("xb") as output:
        output.write(wav)
    return dict(review_id=opaque, official_clip_id=clip, member=name, crc32=f"{crc:08x}",
                wav_sha256=sha256(wav).hexdigest(), pcm_sha256=sha256(samples).hexdigest(),
                sample_rate=44100, frames=frames, **candidate)


def select(candidates, members):
    groups, clips = set(), []
    for category in FAMILIES:
        eligible = sorted((clip for clip, row in candidates.items() if row["category"] == category),
                          key=lambda clip: (-members[clip][4], int(clip)))
        count = 0
        for clip in eligible:
            group = candidates[clip]["uploader_group_sha256"]
            if group not in groups:
                clips.append(clip)
                groups.add(group)
                count += 1
            if count == 4:
                break
        require(count == 4, "Insufficient provisional clips for balanced pilot")
    return clips


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--intake", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raw = args.intake.read_bytes()
    intake = json.loads(raw)
    require(intake["ground_truth_md5"] == GROUND_TRUTH_MD5 and intake["metadata_md5"] == METADATA_MD5
            and intake["official_eval_rows"] == 10231 and intake["clip_ids_overlap"] == 0,
            "Unexpected provisional FSD50K intake")
    candidates = intake["filtered_candidates"]
    members, directory_digest = catalog()
    selected = select(candidates, members)
    require(sum(members[clip][3] for clip in selected) < 48 * 1024 * 1024, "Pilot exceeds archive transfer budget")
    args.out.mkdir()
    listening = args.out / "listening"
    listening.mkdir()
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [pool.submit(stage, listening, clip, candidates[clip], members[clip]) for clip in selected]
        results = [task.result() for task in tasks]
    report = dict(scope="provisional listening pilot, no approved exposure", approved_exposure_seconds=0,
                  human_review_complete=False, source_intake_sha256=sha256(raw).hexdigest(),
                  zip_directory_sha256=directory_digest, clips=results)
    with (args.out / "source-receipts.json").open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
