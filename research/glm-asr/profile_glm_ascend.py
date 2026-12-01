"""Reconstruct cold GLM ASCEND timings from frozen case receipts and raw logs."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qwen3-ar1"))
from export_baseline_timings import summarize


MEASURES = ("audio_ms", "prefill_ms", "cold_request_wall_ms", "cold_wall_rtf",
            "first_token_ms", "decode_ms", "cpu_ms", "peak_rss_kib")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def index_by_wav(rows):
    indexed = {row["wav"]: row for row in rows}
    if not indexed or len(indexed) != len(rows):
        raise ValueError("Missing or duplicate case WAV")
    return indexed


def read_log(path):
    records = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        key, *values = line.split(",")
        records[key].append(values)
    return records


def row_from_log(fixture, receipt, path):
    raw = read_log(path)
    tokens = [(int(index), int(token)) for index, token in raw["token"]]
    if tokens != list(enumerate(receipt["output_tokens"])) or not tokens or raw["stop"] != [[receipt["stop"]]]:
        raise ValueError(f"Token or stop differs from the raw log: {path}")
    for field in ("id", "language", "seconds", "seconds_group", "sha256"):
        if receipt[field] != fixture[field]:
            raise ValueError(f"Selection differs for {fixture['wav']}: {field}")
    row = {**fixture, "stop": receipt["stop"], "output_tokens": len(tokens), "prompt_tokens": receipt["tokens"],
           "log": path.name, "thermal_before": receipt["thermal_before"], "thermal_after": receipt["thermal_after"]}
    for stage in ("audio_ms", "prefill_ms"):
        if len(raw[stage]) != 1 or len(raw[stage][0]) != 1 or float(raw[stage][0][0]) != receipt[stage]:
            raise ValueError(f"Stage timing differs from the raw log: {path}/{stage}")
        row[stage] = receipt[stage]
    wall_ms, seconds = receipt["cold_request_wall_ms"], fixture["seconds"]
    if not all(math.isfinite(value) and value > 0 for value in (wall_ms, seconds, row["audio_ms"], row["prefill_ms"])):
        raise ValueError(f"Invalid timing measurements: {path}")
    if wall_ms < row["audio_ms"] + row["prefill_ms"]:
        raise ValueError(f"Stage totals exceed cold request wall time: {path}")
    row.update(cold_request_wall_ms=wall_ms, cold_wall_rtf=wall_ms / (1000 * seconds))
    for field in ("first_token_ms", "decode_ms", "cpu_ms", "peak_rss_kib"):
        values = raw[f"profile_{field}"]
        if len(values) > 1 or (values and len(values[0]) != 1):
            raise ValueError(f"Unexpected profiling records: {path}/{field}")
        row[field] = float(values[0][0]) if values else None
        if row[field] is not None and (not math.isfinite(row[field]) or row[field] <= 0):
            raise ValueError(f"Invalid profiling value: {path}/{field}")
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    selection = read_json(args.study / "selection.json")
    phone = args.study / "phone"
    result = read_json(phone / "results.json")
    target = index_by_wav(selection["cases"])
    observed = index_by_wav(result["cases"])
    if target.keys() != observed.keys() or len({row["name"] for row in observed.values()}) != len(observed):
        raise ValueError("Cold-run coverage does not match the frozen selection")
    rows = [row_from_log(sample, observed[wav], phone / f"{observed[wav]['name']}.log") for wav, sample in target.items()]
    groups = defaultdict(list)
    for row in rows:
        language = row["language"]
        minimum, maximum = row["seconds_group"]
        groups[f"language:{language}"].append(row)
        groups[f"seconds:{minimum:g}-{maximum:g}"].append(row)
        groups[f"{language}:{minimum:g}-{maximum:g}"].append(row)
    report = dict(dataset=selection["dataset"], dataset_revision=selection["revision"], split=selection["split"],
                  model_revision=result["model_revision"], runner_sha256=result["runner_sha256"],
                  all=summarize(rows, MEASURES), strata={key: summarize(group, MEASURES)
                                                        for key, group in groups.items()}, rows=rows)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["all"], indent=2))


if __name__ == "__main__":
    main()
