"""Audit the publisher's MagicData-RAMC filename lists without opening audio or labels."""

import argparse
from datetime import date
from hashlib import sha1
from itertools import combinations
import json
from pathlib import Path
import re

from pv_next_eval import require


REVISION = "3f945d23f3707fd2a7972f6730ebc5053d5f15bb"
SPLITS = {
    "train": ("13b05dd01e1e1d499a459ef8aa176496c67a20df", 289),
    "dev": ("1afbee5ea1b41c23ae8a547cd73b695771b64522", 19),
    "test": ("cb3c1ef9e980253515a53ae2c0403251d4df134b", 43),
}
FILENAME = re.compile(r"CTS-CN-F2F-(2019-\d{2}-\d{2})-\d+\.wav")


def audit(folder):
    files = {}
    splits = {}
    for split, (blob, count) in SPLITS.items():
        data = (folder / (split + ".tsv")).read_bytes()
        git_header = f"blob {len(data)}\0".encode()
        require(sha1(git_header + data).hexdigest() == blob, f"Publisher blob changed: {split}")
        names = data.decode("ascii").splitlines()
        files[split] = set(names)
        require(len(names) == len(files[split]) == count, f"Wrong split size or duplicate: {split}")
        dates = set()
        for name in names:
            match = FILENAME.fullmatch(name)
            require(match is not None, f"Unexpected filename in {split}")
            dates.add(date.fromisoformat(match[1]))
        splits[split] = dict(blob_sha1=blob, recording_count=count, filename_date_count=len(dates),
                             earliest_filename_date=min(dates).isoformat(), latest_filename_date=max(dates).isoformat())

    overlap = {f"{left}/{right}": len(files[left] & files[right])
               for left, right in combinations(SPLITS, 2)}
    require(not any(overlap.values()), "Publisher lists contain cross-split filename collisions")
    return dict(publisher="MagicHub-io/MagicData-RAMC", revision=REVISION,
                scope="Publisher split filename metadata only", splits=splits,
                cross_split_filename_overlap=overlap, participant_identity="unverified",
                audio_identity="unverified", formal_d_core_admissions=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lists", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.lists)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
