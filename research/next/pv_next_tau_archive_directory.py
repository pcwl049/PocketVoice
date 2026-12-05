"""Bind TAU primary-device member locators using ZIP directories alone."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from pv_next_eval import require
from pv_next_negative_eval_metadata import ZIP_CENTRAL, ZIP_END
from pv_next_tau_negative_inventory import CHUNK_BYTES, NAME, RECORD, RELEASE, fetch, inventory


ARCHIVES = (
    (1725644326, "6d0700ebcfb9e6b12d32efad1fed2028"),
    (1782268476, "722366b35e17e5c3d2c890e92b10496c"),
    (1870460027, "ad6979ac7c34e84efca1c1881d0d3999"),
    (1879942752, "dcdb92a534c7bef41bbcd1673f012798"),
    (1823312251, "790621c26bd0f5b5c0741aedcc861bb9"),
    (1828101190, "f0cace66e7033280b69c8ab6bfa05e07"),
    (1728040374, "543aa18b4dcc6d8ff37f1efd75d4f077"),
    (1748627076, "ceba2fec17a888d92a7af37482bf4ac9"),
    (1780517206, "516293ffaa3a11323d9133ee3244710c"),
    (1726310065, "1062165b25a3598f0642747109a308e5"),
    (1743668224, "750b289b80f3a3a1ed32458e7ce59f99"),
    (1739731028, "57e647a1988e3391296c8aa1dc97e806"),
    (1834647884, "504b3baaf7ae288c022d430271c2a6a9"),
    (1846325546, "191657ce56acfcb87e893befe017ecc4"),
    (1868661026, "a2c9f5bb65a2a8b0ded5f43b225e1125"),
    (443420112, "1dba9bb4d53cfa6e6b424e1fd28c7013"),
)


def ranged(name, archive_bytes, start, size):
    end = start + size - 1
    request = Request(f"{RECORD}/files/{name}?download=1", headers={"Range": f"bytes={start}-{end}"})
    with urlopen(request, timeout=25) as response:
        require(response.status == 206 and response.headers.get("Content-Range")
                == f"bytes {start}-{end}/{archive_bytes}", "Unexpected TAU audio directory range")
        raw = response.read(size + 1)
    require(len(raw) == size, "Incomplete TAU audio directory range")
    return raw


def members(table, count, directory_offset):
    mapped = {}
    offset = 0
    for _ in range(count):
        require(offset + ZIP_CENTRAL.size <= len(table), "Truncated TAU ZIP directory")
        header = ZIP_CENTRAL.unpack_from(table, offset)
        offset += ZIP_CENTRAL.size
        name_size, extra_size, comment_size = header[10:13]
        name = table[offset:offset + name_size].decode("ascii")
        offset += name_size + extra_size + comment_size
        require(header[0] == b"PK\x01\x02" and offset <= len(table), "Invalid TAU central directory entry")
        path = name.removeprefix(RELEASE + "/")
        require(path != name and NAME.fullmatch(path) is not None and path not in mapped
                and header[13] == 0 and header[4] in (ZIP_STORED, ZIP_DEFLATED)
                and not header[3] & 1 and header[8] > 0 and header[9] > 44
                and header[16] + header[8] < directory_offset,
                "Unexpected, duplicate or encrypted TAU archive member")
        mapped[path] = dict(member=name, compressed_bytes=header[8], wav_bytes=header[9],
                           crc32=f"{header[7]:08x}", method=header[4], local_header_offset=header[16])
    require(offset == len(table), "Unconsumed entries in TAU central directory")
    return mapped


def read_directory(part, specification):
    name = f"{RELEASE}.audio.{part}.zip"
    archive_bytes, md5_declared = specification
    footer = ranged(name, archive_bytes, archive_bytes - ZIP_END.size, ZIP_END.size)
    sig, disk, directory_disk, count_disk, count, size, offset, comment = ZIP_END.unpack(footer)
    require(sig == b"PK\x05\x06" and disk == directory_disk == comment == 0
            and 0 < count == count_disk < 23041 and 0 < size <= 512 * 1024
            and 0 < offset and offset + size + ZIP_END.size == archive_bytes,
            "Unexpected TAU ZIP directory location")
    table = b"".join(ranged(name, archive_bytes, offset + step, min(CHUNK_BYTES, size - step))
                     for step in range(0, size, CHUNK_BYTES))
    values = members(table, count, offset)
    return dict(name=name, archive_bytes=archive_bytes, published_md5=md5_declared,
                directory_bytes_read=size + ZIP_END.size, directory_sha256=sha256(table).hexdigest(),
                listed_members=len(values)), values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    with ZipFile(BytesIO(fetch("meta"))) as archive:
        metadata = archive.read(f"{RELEASE}/meta.csv").decode("utf-8-sig")
    counted = inventory(metadata)
    table = {row["filename"]: row for row in csv.DictReader(StringIO(metadata), delimiter="\t")}
    entries = {}
    archives = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(read_directory, index, spec) for index, spec in enumerate(ARCHIVES, start=1)]
        for future in futures:
            summary, observed = future.result()
            require(not entries.keys() & observed.keys(), "TAU member occurs in multiple released ZIPs")
            archives.append(summary)
            entries.update({k: dict(v, archive=summary["name"]) for k, v in observed.items()})
    require(entries.keys() == table.keys(), "Released ZIP directories do not match metadata member inventory")
    primary = [dict(entries[key], location_group=table[key]["identifier"], scene=table[key]["scene_label"])
               for key in sorted(entries) if table[key]["source_label"] == "a"]
    require(len(primary) == counted["primary_segments"], "Unexpected primary-device locators")
    report = dict(scope="directory-only candidate locators; experimental non-commercial licence requires scope review",
                  publisher=RECORD, metadata_sha256=sha256(metadata.encode()).hexdigest(), archives=archives,
                  directory_bytes_read=sum(row["directory_bytes_read"] for row in archives),
                  primary_nominal_hours=counted["primary_nominal_hours"], primary_member_count=len(primary),
                  primary_compressed_bytes=sum(row["compressed_bytes"] for row in primary),
                  audio_members_downloaded=0, approved_exposure_seconds=0, members=primary)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    print(json.dumps({key: value for key, value in report.items() if key not in ("archives", "members")}))


if __name__ == "__main__":
    main()
