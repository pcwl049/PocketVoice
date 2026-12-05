"""Find provisional CC0 environmental clips outside all FSD50K development uploaders."""

import argparse
from collections import Counter
import csv
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import struct
from urllib.request import Request, urlopen
from zipfile import ZipFile

from pv_next_eval import require


CC0 = "http://creativecommons.org/publicdomain/zero/1.0/"
FAMILIES = {
    "keyboard": {"Computer_keyboard", "Typing"},
    "home_movement": {"Door", "Doorbell", "Sliding_door", "Walk_and_footsteps"},
    "household_background": {"Mechanical_fan", "Bathtub_(filling_or_washing)",
                             "Sink_(filling_or_washing)", "Water_tap_and_faucet"},
    "weather": {"Rain", "Raindrop", "Thunder", "Thunderstorm", "Wind"},
}
ANCESTORS = {"Sounds_of_things", "Natural_sounds", "Domestic_sounds_and_home_sounds",
             "Domestic_sounds,_home_sounds", "Human_sounds", "Human_group_actions", "Hands",
             "Surface_contact", "Liquid", "Water", "Noise", "Mechanical_sound"}
METADATA_MD5 = "b9ea0c829a411c1d42adb9da539ed237"
GROUND_TRUTH_MD5 = "ca27382c195e37d2269c4c866dd73485"
EVAL_AUDIO = "https://zenodo.org/records/4060432/files/FSD50K.eval_audio.zip?download=1"
EVAL_ZIP_BYTES = 3037675767
EVAL_DIRECTORY = (3036675385, 1000284)
ZIP_END = struct.Struct("<4s4H2IH")
ZIP_CENTRAL = struct.Struct("<4s6H3I5H2I")
PCM_BYTES_PER_SECOND = 44100 * 2
DIRECTORY_RANGE_BYTES = 128 * 1024


def open_archive(directory, name, digest):
    path = directory / f"FSD50K.{name}.zip"
    with path.open("rb") as archive:
        require(file_digest(archive, "md5").hexdigest() == digest, f"FSD50K {name} archive identity changed")
    return ZipFile(path)


def uploader_key(info):
    return info["uploader"].strip().casefold()


def select(eval_rows, eval_metadata, development):
    dev_uploaders = {uploader_key(item) for item in development.values()} - {""}
    classes = set().union(*FAMILIES.values())
    exclusions, family_counts = Counter(), Counter()
    candidates = {}
    for row in eval_rows:
        clip = row["fname"]
        info = eval_metadata[clip]
        labels = set(row["labels"].split(","))
        possible = [name for name, options in FAMILIES.items() if labels & options]
        if len(possible) != 1 or labels - classes - ANCESTORS:
            exclusions["outside_weak_label_policy"] += 1
            continue
        if info["license"] != CC0:
            exclusions["not_cc0"] += 1
            continue
        uploader = uploader_key(info)
        if not uploader or uploader in dev_uploaders:
            exclusions["missing_or_development_uploader"] += 1
            continue
        category, = possible
        group_id = sha256(("FSD50K-v1-uploader\0" + uploader).encode()).hexdigest()
        candidates[clip] = dict(category=category, uploader_group_sha256=group_id)
        family_counts[category] += 1
    all_eval_uploaders = {uploader_key(item) for item in eval_metadata.values()} - {""}
    return dict(filtered_candidates=candidates, candidate_count=len(candidates), family_counts=family_counts,
                distinct_candidate_uploader_groups=len({item["uploader_group_sha256"]
                                                        for item in candidates.values()}),
                development_uploader_groups=len(dev_uploaders),
                all_eval_uploader_groups=len(all_eval_uploaders),
                eval_groups_also_in_development=len(dev_uploaders & all_eval_uploaders), exclusions=exclusions)


def audit(directory):
    with open_archive(directory, "metadata", METADATA_MD5) as metadata:
        dev = json.loads(metadata.read("FSD50K.metadata/dev_clips_info_FSD50K.json"))
        evaluation = json.loads(metadata.read("FSD50K.metadata/eval_clips_info_FSD50K.json"))
    with open_archive(directory, "ground_truth", GROUND_TRUTH_MD5) as labels:
        raw = labels.read("FSD50K.ground_truth/eval.csv").decode("utf-8")
    rows = list(csv.DictReader(raw.splitlines()))
    ids = {row["fname"] for row in rows}
    require(len(dev) == 40966 and len(evaluation) == len(rows) == len(ids) == 10231
            and evaluation.keys() == ids and all(clip.isascii() and clip.isdecimal() for clip in ids)
            and not dev.keys() & ids, "Unexpected FSD50K release split or metadata identity")
    return dict(scope="official evaluation metadata for provisional D-negative custody",
                source="10.5281/zenodo.4060432", metadata_md5=METADATA_MD5, ground_truth_md5=GROUND_TRUTH_MD5,
                official_eval_rows=len(rows), compared_development_rows=len(dev), clip_ids_overlap=0,
                audio_files_opened=0, approved_exposure_seconds=0, human_review_complete=False,
                **select(rows, evaluation, dev))


def get_range(start, length):
    end = start + length - 1
    request = Request(EVAL_AUDIO, headers={"Range": f"bytes={start}-{end}"})
    with urlopen(request, timeout=25) as response:
        require(response.status == 206
                and response.headers.get("Content-Range") == f"bytes {start}-{end}/{EVAL_ZIP_BYTES}",
                "Zenodo did not serve the pinned eval archive range")
        data = response.read(length + 1)
    require(len(data) == length, "Incomplete Zenodo directory response")
    return data


def central_directory_sizes(table):
    offset = 0
    sizes = {}
    directory_entry = False
    for _ in range(10232):
        header = ZIP_CENTRAL.unpack_from(table, offset)
        name_offset = offset + ZIP_CENTRAL.size
        name_bytes, extra_bytes, comment_bytes = header[10:13]
        name = table[name_offset:name_offset + name_bytes].decode("ascii")
        offset = name_offset + name_bytes + extra_bytes + comment_bytes
        require(header[0] == b"PK\x01\x02" and offset <= len(table), "Malformed eval ZIP directory")
        if name == "FSD50K.eval_audio/":
            require(not directory_entry, "Duplicate eval directory entry")
            directory_entry = True
            continue
        match = re.fullmatch(r"FSD50K\.eval_audio/([0-9]+)\.wav", name)
        require(match is not None and match[1] not in sizes and 44 < header[9] < 3_000_000,
                "Unexpected eval audio directory entry")
        sizes[match[1]] = header[9]
    require(directory_entry and offset == len(table) and len(sizes) == 10231, "Incomplete eval ZIP directory")
    return sizes


def exposure_ceiling(candidates):
    # Read only the ZIP footer and central directory, never any member payload.
    footer = get_range(EVAL_ZIP_BYTES - ZIP_END.size, ZIP_END.size)
    start, count = EVAL_DIRECTORY
    require(ZIP_END.unpack(footer) == (b"PK\x05\x06", 1, 1, 10232, 10232, count, start, 0),
            "Unexpected official evaluation archive footer")
    table = b"".join(get_range(start + index, min(DIRECTORY_RANGE_BYTES, count - index))
                     for index in range(0, count, DIRECTORY_RANGE_BYTES))
    sizes = central_directory_sizes(table)
    total, per_group, by_category = 0, {}, Counter()
    for clip, row in candidates.items():
        size = sizes[clip]
        total += size
        group = row["uploader_group_sha256"]
        per_group[group] = max(per_group.get(group, 0), size)
        by_category[row["category"]] += size
    return dict(method="all WAV bytes divided by the documented PCM byte rate, inclusive of WAV headers",
                archive_directory_bytes_read=count + ZIP_END.size,
                all_candidate_upper_seconds=total / PCM_BYTES_PER_SECOND,
                one_per_uploader_upper_seconds=sum(per_group.values()) / PCM_BYTES_PER_SECOND,
                upper_seconds_by_category={key: value / PCM_BYTES_PER_SECOND for key, value in by_category.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--bound-archive", action="store_true", help="Estimate exposure from the remote ZIP directory")
    args = parser.parse_args()
    result = audit(args.source)
    if args.bound_archive:
        result["prior_to_listening_ceiling"] = exposure_ceiling(result["filtered_candidates"])
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps({key: value for key, value in result.items() if key != "filtered_candidates"}, indent=2))


if __name__ == "__main__":
    main()
