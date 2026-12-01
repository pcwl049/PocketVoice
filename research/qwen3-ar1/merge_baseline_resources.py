"""Join timestamped resource replays with the frozen ASCEND token and text archive."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median


def baseline(path):
    rows = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row["wav"] in rows:
                raise ValueError(f"Duplicate frozen segment: {row['wav']}")
            rows[row["wav"]] = row
    return rows


def merged_rows(path, model, frozen):
    seen = set()
    for batch in sorted(path.glob(f"{model}-[0-9]*.json")):
        doc = json.loads(batch.read_text(encoding="utf-8"))
        if doc["model"] != model:
            raise ValueError(f"Wrong model in {batch}")
        for record in doc["segments"]:
            name = record["wav"]
            if name in seen or name not in frozen:
                raise ValueError(f"Unexpected replay segment: {name}")
            seen.add(name)
            archive = frozen[name]
            if (record["tokens"], record["stop"]) != (archive["tokens"], archive["stop"]):
                raise ValueError(f"Replay changes frozen tokens or stop: {name}")
            yield dict(id=archive["id"], wav=name, language=archive["language"],
                       utterance_reference=archive["utterance_reference"], prediction=archive["prediction"],
                       audio_seconds=archive["audio_seconds"], replay_batch=batch.name,
                       replay_raw_log=doc["raw"], frozen_timing_log=archive["log"],
                       **{key: value for key, value in record.items() if key != "wav"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=("06", "17"))
    parser.add_argument("frozen", type=Path)
    parser.add_argument("batches", type=Path)
    parser.add_argument("requests", type=Path)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--partial", action="store_true", help="label a checkpoint from a run still in progress")
    args = parser.parse_args()
    frozen = baseline(args.frozen)
    rows = list(merged_rows(args.batches, args.model, frozen))
    if not rows:
        raise ValueError("No committed replay batches")
    missing = sorted(frozen.keys() - {r["wav"] for r in rows})
    if missing and not args.partial:
        raise ValueError(f"Missing {len(missing)} frozen segments")
    graph_calls = Counter()
    for row in rows:
        graph_calls.update(row["graph_calls"])
    thermal = [r["nearest_device_thermal_sample"] for r in rows if r.get("nearest_device_thermal_sample")]
    summary = dict(model=args.model, status="partial" if missing else "complete", planned_segments=len(frozen),
                   matched_segments=len(rows), utterances=len({r["id"] for r in rows}), missing=missing,
                   stop_reasons=Counter(r["stop"] for r in rows), graph_calls=graph_calls,
                   cpu_user_ms_p50=median(r["request_usage"]["user_cpu_us"] for r in rows) / 1000,
                   cpu_system_ms_p50=median(r["request_usage"]["system_cpu_us"] for r in rows) / 1000,
                   observed_process_peak_rss_kib=max(r["request_usage"]["process_lifetime_peak_rss_kib"] for r in rows),
                   requests_with_nearby_battery_thermal_sample=len(thermal),
                   max_thermal_sample_gap_ms=max((s["gap_ms"] for s in thermal), default=None),
                   observed_battery_temperature_c=[min(s["battery_c"] for s in thermal),
                                                   max(s["battery_c"] for s in thermal)] if thermal else None)
    with args.requests.open("w", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    args.summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Merged {len(rows)}/{len(frozen)} pinned replay records")


if __name__ == "__main__":
    main()
