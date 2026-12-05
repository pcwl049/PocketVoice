"""Find provisional Clotho CC0 listening material that is separate from FSD50K."""

import argparse
from collections import Counter
import csv
from hashlib import md5, sha256
from io import StringIO
import json
from pathlib import Path
from urllib.request import Request, urlopen

from pv_next_eval import require
from pv_next_negative_eval_metadata import METADATA_MD5, open_archive


SOURCE = "https://zenodo.org/records/4783391"
FILES = {
    "development": ("170d20935ecfdf161ce1bb154118cda5", 830797),
    "validation": ("2e010427c56b1ce6008b0f03f41048ce", 224803),
    "evaluation": ("13946f054d4e1bf48079813aac61bf77", 225311),
}
CC0 = "creativecommons.org/publicdomain/zero/1.0"
METADATA_RANGE = 128 * 1024


def fetch_rows(split):
    checksum, size = FILES[split]
    url = f"{SOURCE}/files/clotho_metadata_{split}.csv?download=1"
    raw = bytearray()
    for start in range(0, size, METADATA_RANGE):
        end = min(size, start + METADATA_RANGE) - 1
        request = Request(url, headers={"Range": f"bytes={start}-{end}"})
        with urlopen(request, timeout=25) as response:
            require(response.status == 206 and
                    response.headers.get("Content-Range") == f"bytes {start}-{end}/{size}",
                    f"Unexpected Clotho {split} metadata range")
            chunk = response.read(end - start + 2)
        require(len(chunk) == end - start + 1, f"Incomplete Clotho {split} metadata range")
        raw.extend(chunk)
    require(len(raw) == size and md5(raw).hexdigest() == checksum, "Clotho metadata release identity changed")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        require(split != "evaluation", "Unexpected encoding in the evaluation metadata")
        # The earlier release tables contain legacy-encoded credit text. Only ASCII source IDs are used from them.
        text = raw.decode("iso-8859-1")
    rows = list(csv.DictReader(StringIO(text)))
    require(rows and {"file_name", "sound_id", "start_end_samples", "manufacturer", "license"} <= rows[0].keys(),
            "Unexpected Clotho metadata columns")
    return rows


def select(rows, excluded_ids):
    ids = Counter(row["sound_id"].strip() for row in rows)
    excluded = Counter()
    selected = []
    for row in rows:
        uid = row["sound_id"].strip()
        license_url = row["license"].strip().removesuffix("/")
        if license_url not in {f"https://{CC0}", f"http://{CC0}"}:
            excluded["not_cc0"] += 1
            continue
        if not uid.isascii() or not uid.isdecimal() or ids[uid] != 1:
            excluded["missing_or_repeated_original_id"] += 1
            continue
        if uid in excluded_ids:
            excluded["already_in_fsd50k_or_clotho_development_or_validation"] += 1
            continue
        path = row["file_name"]
        require("/" not in path and "\\" not in path and path.lower().endswith(".wav"),
                "Unexpected Clotho audio locator")
        credit = row["manufacturer"].strip().casefold()
        group = sha256(("clotho-credited-manufacturer\0" + credit).encode()).hexdigest() if credit else None
        selected.append(dict(freesound_id=uid, release_member=path, per_clip_license="CC0-1.0",
                             credited_manufacturer_group=group, source_sample_offsets=row["start_end_samples"] or None))
    return sorted(selected, key=lambda row: int(row["freesound_id"])), excluded


def audit(source):
    with open_archive(source, "metadata", METADATA_MD5) as archive:
        fsd_ids = set().union(*(json.loads(archive.read(f"FSD50K.metadata/{split}_clips_info_FSD50K.json"))
                                for split in ("dev", "eval")))
    earlier_splits = [fetch_rows(split) for split in ("development", "validation")]
    previous_ids = {row["sound_id"].strip() for rows in earlier_splits for row in rows}
    evaluation = fetch_rows("evaluation")
    eval_ids = {row["sound_id"].strip() for row in evaluation}
    require(len(evaluation) == 1045 and len(fsd_ids) == 51197, "Unexpected release coverage")
    candidates, excludes = select(evaluation, fsd_ids | previous_ids)
    return dict(scope="provisional listening inventory; audio and captions were not opened",
                dataset=SOURCE, metadata_files=FILES, fsd50k_ids_checked=len(fsd_ids),
                clotho_development_rows=len(earlier_splits[0]), clotho_validation_rows=len(earlier_splits[1]),
                evaluation_rows=len(evaluation), evaluation_ids_also_in_fsd50k=len(eval_ids & fsd_ids),
                evaluation_ids_also_in_clotho_development_or_validation=len(eval_ids & previous_ids),
                candidate_count=len(candidates), exclusion_counts=excludes,
                candidates_with_missing_offsets=sum(row["source_sample_offsets"] is None for row in candidates),
                candidate_manufacturer_codes=len({row["credited_manufacturer_group"] for row in candidates
                                                  if row["credited_manufacturer_group"] is not None}),
                approved_exposure_seconds=0, candidates=candidates)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fsd-source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.fsd_source)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    print(json.dumps({key: value for key, value in report.items() if key != "candidates"}, indent=2))
