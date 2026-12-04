"""Stage untouched DEMAND source channels locally for independent interval listening."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest, sha256
from io import BytesIO, RawIOBase
import json
from pathlib import Path
import re
import wave
from zipfile import ZipFile

import requests
from urllib3.exceptions import ReadTimeoutError

from pv_next_eval import require


RECORD = "https://zenodo.org/records/1227121"
CATALOG = "https://zenodo.org/api/records/1227121"
DEVELOPMENT = {"NRIVER_16k.zip", "DWASHING_16k.zip"}
NAME = re.compile(r"([A-Z]+)_16k\.zip\Z")
RATE = 16000


class RemoteZip(RawIOBase):
    block_size = 1024 * 1024
    transfer_limit = 25 * 1024 * 1024

    def __init__(self, session, url, size):
        self.session, self.url, self.size = session, url, size
        self.position = self.transfer_bytes = 0
        self.block_offset, self.block = -1, b""

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        self.position = {0: 0, 1: self.position, 2: self.size}[whence] + offset
        require(self.position >= 0, "Negative ZIP seek")
        return self.position

    def read_range(self, start, stop):
        count = stop - start + 1
        require(self.transfer_bytes + count <= self.transfer_limit, "One-channel transfer budget exceeded")
        for attempt in range(2):
            try:
                with self.session.get(self.url, headers={"Range": f"bytes={start}-{stop}"},
                                      timeout=(15, 45), stream=True) as response:
                    require(response.status_code == 206 and
                            response.headers.get("Content-Range") == f"bytes {start}-{stop}/{self.size}",
                            "Unexpected DEMAND archive range")
                    data = response.raw.read(count)
                break
            except (ReadTimeoutError, requests.exceptions.Timeout):
                if attempt:
                    raise
        self.transfer_bytes += len(data)
        require(len(data) == count, "Incomplete DEMAND archive range")
        return data

    def read(self, size=-1):
        remaining = max(0, self.size - self.position)
        if size >= 0:
            remaining = min(remaining, size)
        data = bytearray()
        while remaining:
            offset = self.position // self.block_size * self.block_size
            if offset != self.block_offset:
                self.block = self.read_range(offset, min(offset + self.block_size, self.size) - 1)
                self.block_offset = offset
            inside = self.position - offset
            count = min(remaining, len(self.block) - inside)
            data.extend(self.block[inside:inside + count])
            self.position += count
            remaining -= count
        return bytes(data)


def verify_catalog(path):
    receipt = json.loads(path.read_text(encoding="utf-8"))
    require(receipt["catalog"] == CATALOG and set(receipt["known_development_archives"]) == DEVELOPMENT,
            "Unexpected prior DEMAND intake")
    expected = {row["name"]: (row["size"], row["publisher_checksum"]) for row in receipt["provisional_archives"]}
    with requests.get(CATALOG, timeout=(10, 25)) as res:
        res.raise_for_status()
        live = {row["key"]: (row["size"], row["checksum"]) for row in res.json()["files"] if NAME.fullmatch(row["key"])}
    require(len(expected) == 15 and live.keys() == expected.keys() | DEVELOPMENT
            and all(live.get(name) == entry for name, entry in expected.items()), "DEMAND scene inventory changed")
    return expected


def stage(out, name, declaration):
    size, publisher_digest = declaration
    scene = NAME.fullmatch(name)[1]
    recording_id = f"DEMAND:1227121:{scene}"
    opaque = sha256(("pocketvoice-g04-review-v1:" + recording_id).encode()).hexdigest()[:20]
    wav_path = out / "listening" / f"{opaque}.wav"
    metadata = out / "receipts" / f"{opaque}.json"
    if metadata.exists():
        saved = json.loads(metadata.read_text(encoding="utf-8"))
        with wav_path.open("rb") as handle:
            require(saved["source_root"] == recording_id and saved["publisher_archive_checksum"] == publisher_digest
                    and file_digest(handle, "sha256").hexdigest() == saved["wav_sha256"], "Staged DEMAND source changed")
        return saved
    with requests.Session() as session:
        source = RemoteZip(session, f"{RECORD}/files/{name}", size)
        with ZipFile(source) as archive:
            member, = (entry for entry in archive.infolist() if entry.filename == f"{scene}/ch01.wav")
            require(0 < member.file_size <= 15 * 1024 * 1024, "Unexpected DEMAND WAV member size")
            data = archive.read(member)
    with wave.open(BytesIO(data), "rb") as pcm:
        frames = pcm.getnframes()
        require((pcm.getframerate(), pcm.getsampwidth(), pcm.getnchannels()) == (RATE, 2, 1) and frames > 0,
                "Unexpected DEMAND WAV format")
        payload = pcm.readframes(frames)
        require(len(payload) == frames * 2, "Incomplete PCM member")
    result = dict(source_root=recording_id, archive=name, publisher_archive_checksum=publisher_digest,
                  member=member.filename, member_crc32=f"{member.CRC:08x}", transfer_bytes=source.transfer_bytes,
                  id=opaque, wav=wav_path.name, wav_sha256=sha256(data).hexdigest(), pcm_sha256=sha256(payload).hexdigest(),
                  source_channel=1, source_window=[0, frames], sample_rate=RATE)
    if wav_path.exists():
        with wav_path.open("rb") as handle:
            require(file_digest(handle, "sha256").hexdigest() == result["wav_sha256"], "Unreceipted audio differs")
    else:
        with wav_path.open("xb") as handle:
            handle.write(data)
    with metadata.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2)
        handle.write("\n")
    print(f"Staged {scene}: {frames / RATE:.3f} s", flush=True)
    return result


def intake(catalog, out, workers):
    expected = verify_catalog(catalog)
    out.mkdir(exist_ok=True)
    for name in ("listening", "receipts"):
        (out / name).mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda item: stage(out, *item), sorted(expected.items())))
    require(len({row["pcm_sha256"] for row in results}) == len(results), "Exact recording duplication")
    review = dict(observer_id="", entries=[{key: row[key] for key in ("id", "wav", "pcm_sha256",
                                                                    "source_window", "sample_rate")}
                                           | dict(decision="pending", retained_windows=[]) for row in results])
    for name, content in (
        ("listening/review-template.json", review),
        ("source-receipts.json", dict(source=RECORD, full_archive_checksums_verified=False,
                                     approved_exposure_seconds=0, total_seconds=sum(row["source_window"][1]
                                                                                     for row in results) / RATE,
                                     excluded_development_archives=sorted(DEVELOPMENT), recordings=results)),
    ):
        with (out / name).open("x", encoding="utf-8") as handle:
            json.dump(content, handle, indent=2)
            handle.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=2)
    args = parser.parse_args()
    intake(args.catalog, args.out, args.workers)
