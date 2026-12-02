"""Compare the two archived ASCEND timings by input, across separate device runs."""
import argparse
import hashlib
import json
import math
from pathlib import Path
from zipfile import ZipFile

from export_baseline_timings import percentiles
from replay_frozen import parse_log


STOCK = "ascend-htp-06"
CANDIDATE = "ascend-htp-06-head-cover-formal"
TIMINGS = ("first_token_wall_ms", "warm_wall_ms", "real_time_factor", "head_graph_ms_per_output_token")


def segments(data):
    rows = {}
    for line in data.decode("utf-8-sig").splitlines():
        clip = json.loads(line)
        for part in clip["segments"]:
            if part["wav"] in rows:
                raise ValueError(f"Duplicate segment: {part['wav']}")
            rows[part["wav"]] = dict(id=clip["id"], **part)
    return rows


def values(row, seconds):
    first, warm = row["first_token_wall_ms"], row["warm_wall_ms"]
    head = row["profile"][3] / len(row["tokens"])
    result = dict(zip(TIMINGS, (first, warm, warm / (1000 * seconds), head), strict=True))
    if not all(math.isfinite(value) and value > 0 for value in result.values()):
        raise ValueError(f"Invalid timing: {row['wav']}")
    return result


def audit(archive):
    stock = archive.read(f"{STOCK}/results.jsonl")
    run = json.loads(archive.read(f"{CANDIDATE}/run.json"))
    if (hashlib.sha256(stock).hexdigest() != run["stock_sha256"]
            or hashlib.sha256(archive.read("ascend-test/manifest.json")).hexdigest() != run["manifest_sha256"]):
        raise ValueError("Stock results or segmentation differ from the candidate experiment")
    base = segments(stock)
    candidate = segments(archive.read(f"{CANDIDATE}/results.jsonl"))
    audio = json.loads(archive.read("wav-sha256.json"))
    coverage = set()
    fields = ("wav", "tokens", "stop", "profile", "first_token_wall_ms", "warm_wall_ms")
    for index in range(165):
        batch = json.loads(archive.read(f"{CANDIDATE}/batch-{index:04d}.json"))
        raw = parse_log(archive.read(f"{CANDIDATE}/{batch['raw']}").decode("utf-8"))
        if batch["run"] != run:
            raise ValueError(f"Mixed candidate run identity: batch {index}")
        for observed, checkpoint in zip(raw, batch["segments"], strict=True):
            name = observed["wav"]
            if (name in coverage or batch["wavs_sha256"][name] != audio[name]
                    or any(observed[key] != checkpoint[key] or observed[key] != candidate[name][key] for key in fields)):
                raise ValueError(f"Candidate timing, WAV or tape mismatch: {name}")
            coverage.add(name)
    if len(base) != 1410 or base.keys() != candidate.keys() or coverage != base.keys() or coverage != audio.keys():
        raise ValueError("Incomplete ASCEND coverage")

    pairs = []
    for name, left in base.items():
        right = candidate[name]
        bounds = tuple(left[key] for key in ("id", "start_frame", "end_frame"))
        if bounds != tuple(right[key] for key in ("id", "start_frame", "end_frame")):
            raise ValueError(f"Different segment bounds: {name}")
        seconds = (bounds[2] - bounds[1]) / 16000
        pairs.append((values(left, seconds), values(right, seconds),
                      len(left["tokens"]) == len(right["tokens"]),
                      (left["tokens"], left["stop"]) == (right["tokens"], right["stop"])))
    groups = {"all": pairs, "same_token_count": [row for row in pairs if row[2]],
              "exact_token_and_stop": [row for row in pairs if row[3]]}
    return dict(scope="matching ASCEND inputs across separate runs", candidate_head_sha256=run["head_sha256"],
                populations={name: dict(segments=len(rows), stock=percentiles([row[0] for row in rows], TIMINGS),
                                        candidate=percentiles([row[1] for row in rows], TIMINGS))
                             for name, rows in groups.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    with ZipFile(args.archive) as source:
        print(json.dumps(audit(source), indent=2))
