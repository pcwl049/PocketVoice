"""Inventory the primary-device TAU 2020 Mobile recordings without acquiring audio."""

import argparse
from collections import Counter
import csv
from hashlib import md5, sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen
from zipfile import ZipFile

from pv_next_eval import require


RECORD = "https://zenodo.org/records/3670167"
RELEASE = "TAU-urban-acoustic-scenes-2020-mobile-development"
FILES = {"doc": (16454, "0239833f3a3b37e00d3fc8eb3a4922b2"),
         "meta": (215206, "ef33bf8d127a05938bd8bbfd3edb453e")}
CHUNK_BYTES = 128 * 1024
NAME = re.compile(r"audio/([a-z_]+)-([a-z]+)-(\d+)-(\d+)-(a|b|c|s[1-6])\.wav")
SCENES = {"airport", "bus", "metro", "metro_station", "park", "public_square",
          "shopping_mall", "street_pedestrian", "street_traffic", "tram"}


def fetch(kind):
    size, published = FILES[kind]
    path = f"{RECORD}/files/{RELEASE}.{kind}.zip?download=1"
    raw = bytearray()
    for begin in range(0, size, CHUNK_BYTES):
        end = min(size, begin + CHUNK_BYTES) - 1
        request = Request(path, headers={"Range": f"bytes={begin}-{end}"})
        with urlopen(request, timeout=25) as response:
            require(response.status == 206 and response.headers.get("Content-Range")
                    == f"bytes {begin}-{end}/{size}", "Unexpected TAU metadata range")
            part = response.read(end - begin + 2)
            require(len(part) == end - begin + 1, "Incomplete TAU metadata range")
            raw.extend(part)
    require(md5(raw).hexdigest() == published, "TAU publisher metadata checksum changed")
    return bytes(raw)


def inventory(metadata):
    rows = csv.DictReader(StringIO(metadata), delimiter="\t")
    require(rows.fieldnames == ["filename", "scene_label", "identifier", "source_label"],
            "Unexpected TAU metadata columns")
    pairs, primary, locations = set(), {}, Counter()
    devices, primary_scenes = Counter(), Counter()
    for row in rows:
        match = NAME.fullmatch(row["filename"])
        require(match is not None, "Unexpected TAU member name")
        scene, city, location, segment, device = match.groups()
        key = scene, city, location, segment
        require(scene in SCENES and row["scene_label"] == scene and row["source_label"] == device
                and row["identifier"] == f"{city}-{location}" and (key, device) not in pairs,
                "TAU source metadata disagrees or repeats a member")
        pairs.add((key, device))
        devices[device] += 1
        if device == "a":
            primary[key] = row["filename"]
            locations[row["identifier"]] += 1
            primary_scenes[scene] += 1
    require(len(pairs) == 23040 and devices["a"] == 14400 and primary_scenes == dict.fromkeys(SCENES, 1440)
            and all(key in primary for key, _ in pairs), "Unexpected official device or synchronous-source coverage")
    return dict(archive_total_segments=len(pairs), counts_by_device=devices, primary_segments=len(primary),
                primary_counts_by_scene=primary_scenes, primary_location_groups=len(locations),
                primary_cities=len({key[1] for key in primary}),
                parallel_or_simulated_segments_excluded=len(pairs) - len(primary),
                primary_nominal_hours=len(primary) * 10 / 3600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    doc, meta = fetch("doc"), fetch("meta")
    with ZipFile(BytesIO(doc)) as archive:
        licence = archive.read(f"{RELEASE}/LICENSE")
        readme = archive.read(f"{RELEASE}/README.md")
    require(b"experimental and non-commercial" in licence and b"strictly prohibited" in licence,
            "Unexpected TAU licence wording")
    with ZipFile(BytesIO(meta)) as archive:
        report = inventory(archive.read(f"{RELEASE}/meta.csv").decode("utf-8-sig"))
    report.update(scope="metadata-only inventory; experimental non-commercial licence requires scope review",
                  record=RECORD, licence_sha256=sha256(licence).hexdigest(), readme_sha256=sha256(readme).hexdigest(),
                  metadata_zip_published_md5=FILES, audio_files_opened=0, approved_exposure_seconds=0)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
