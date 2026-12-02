"""Reconstruct split-utterance replay spans from M0 request and device logs."""
import argparse
from collections import defaultdict
from functools import cache
import json
from zipfile import ZipFile

from export_baseline_timings import percentiles


START = "request_start_epoch_ms"
END = "request_end_epoch_ms"


def audit(archive):
    manifest = json.loads(archive.read("ascend-test/manifest.json"))
    split = {clip["id"]: clip["segments"] for clip in manifest["rows"] if len(clip["segments"]) > 1}
    requests = defaultdict(dict)
    with archive.open("requests.jsonl") as stream:
        for line in stream:
            row = json.loads(line)
            if row["id"] not in split:
                continue
            group = requests[row["model"], row["id"]]
            if row["wav"] in group:
                raise ValueError(f"Duplicate request for {row['model']} {row['wav']}")
            group[row["wav"]] = row

    @cache
    def raw_requests(filename):
        raw = []
        boundary = defaultdict(list)
        for line in archive.read(f"resource-full-20261201/{filename}").decode("utf-8-sig").splitlines():
            key, _, value = line.partition(",")
            if key == "wav":
                raw.append({"wav": value})
            elif key in (START, END):
                if key in raw[-1]:
                    raise ValueError(f"Duplicate timing marker in {filename}")
                raw[-1][key] = int(value)
            elif key in ("ready_epoch_ms", "done_epoch_ms", "runner_exit_code"):
                boundary[key].append(int(value))
        ready, = boundary["ready_epoch_ms"]
        done, = boundary["done_epoch_ms"]
        if boundary["runner_exit_code"] != [0] or any(not ready <= row[START] < row[END] <= done for row in raw):
            raise ValueError(f"Request time outside successful runner lifetime in {filename}")
        return raw

    report = {}
    fields = ("first_to_last_ms", "sum_request_ms", "between_requests_ms")
    for model in ("06", "17"):
        samples = []
        for clip_id, parts in split.items():
            wavs = [p["wav"] for p in parts]
            group = requests[model, clip_id]
            if set(group) != set(wavs) or any(group[p["wav"]][k] != p[k] for p in parts
                                                for k in ("start_frame", "end_frame")):
                raise ValueError(f"Manifest and request frames differ for {model} {clip_id}")
            end_frame = 0
            for part in parts:
                if part["start_frame"] != end_frame or part["end_frame"] <= end_frame:
                    raise ValueError(f"Noncontiguous split frames for {clip_id}")
                end_frame = part["end_frame"]
            replay = [group[w]["resource_replay"] for w in wavs]
            filename, = {r["replay_raw_log"] for r in replay}
            raw = raw_requests(filename)
            offset, = [i for i, row in enumerate(raw) if row["wav"] == wavs[0]]
            block = raw[offset:offset+len(parts)]
            if any(item != {key: row[key] for key in ("wav", START, END)}
                   for item, row in zip(block, replay, strict=True)):
                raise ValueError(f"Replay requests do not match consecutive raw entries for {model} {clip_id}")
            starts, ends = [r[START] for r in block], [r[END] for r in block]
            if any(end > start for end, start in zip(ends[:-1], starts[1:])):
                raise ValueError(f"Unexpected request ordering for {model} {clip_id}")
            span = ends[-1]-starts[0]
            active = sum(end-start for start, end in zip(starts, ends))
            samples.append(dict(first_to_last_ms=span, sum_request_ms=active,
                                between_requests_ms=span-active, frames=end_frame))
        report[model] = {name: dict(utterances=len(rows), measures=percentiles(rows, fields)) for name, rows in (
            ("all_split", samples), ("original_over_8s", [r for r in samples if r["frames"] > 128000]))}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", help="M0 evidence ZIP")
    args = parser.parse_args()
    with ZipFile(args.archive) as archive:
        print(json.dumps(audit(archive), indent=2))
