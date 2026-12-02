"""Export measured baseline stage timings, linked to their raw runner logs."""
import argparse
from collections import Counter
import json
from pathlib import Path
import statistics


STAGES = ("mel_ms", "encoder_ms", "prefill_ms", "first_token_wall_ms", "inference_ms", "warm_wall_ms")
PROFILE = ("prefill_graph_ms", "decode_graph_ms", "block_host_ms", "head_graph_ms", "head_host_ms")
UNAVAILABLE = ("graph_calls", "cpu_ms", "peak_rss_kib", "peak_pss_kib", "dsp_bytes", "battery_temperature_c")
PERFORMANCE = ("first_token_wall_ms", "warm_wall_ms", "real_time_factor")


def indexed_logs(directory):
    by_wav = {}
    setup_by_log = {}
    for path in sorted(directory.glob("batch-*.log")):
        active = None
        setup = {}
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            fields = line.split(",")
            if fields[0] in ("encoder_init_ms", "init_ms") and active is None:
                if fields[0] in setup:
                    raise ValueError(f"Ambiguous runner setup in {path}")
                setup[fields[0]] = float(fields[1])
            elif fields[0] == "wav":
                active = {"log": path.name, "tokens": [], "token_ms": []}
                by_wav.setdefault(fields[1], []).append(active)
            elif active is not None and fields[0] == "token":
                if int(fields[1]) != len(active["tokens"]):
                    raise ValueError(f"Non-contiguous token tape in {path}")
                active["tokens"].append(int(fields[2]))
                active["token_ms"].append(float(fields[3]))
            elif active is not None and fields[0] == "profile":
                active["profile"] = [float(value) for value in fields[1:]]
            elif active is not None and fields[0] == "stop":
                active["stop"] = fields[1]
            elif active is not None and fields[0] in STAGES:
                active[fields[0]] = float(fields[1])
        setup_by_log[path.name] = setup
    return by_wav, setup_by_log


def percentiles(rows, fields):
    measures = {}
    for key in fields:
        values = [row[key] for row in rows if row[key] is not None]
        if len(values) > 1:
            quantiles = statistics.quantiles(values, n=100, method="inclusive")
            p95, p99 = quantiles[94], quantiles[98]
        else:
            p95 = p99 = values[0] if values else None
        measures[key] = dict(coverage=len(values), p50=statistics.median(values) if values else None,
                             p95=p95, p99=p99)
    return measures


def summarize(rows, fields):
    measures = percentiles(rows, fields)
    if "real_time_factor" in measures:
        timed = [row for row in rows if row["real_time_factor"] is not None]
        audio_ms = sum(row["audio_seconds"] * 1000 for row in timed)
        measures["real_time_factor"].update(
            over_one=sum(row["real_time_factor"] > 1 for row in timed),
            duration_weighted=sum(row["warm_wall_ms"] for row in timed) / audio_ms if timed else None,
        )
        over_budget = [r for r in timed if r["real_time_factor"] > 1]
        required = []
        for row in over_budget:
            if len(row["tokens"]) != len(row["token_ms"]):
                raise ValueError(f"Token timings differ from the tape in {row['wav']}")
            post_first_ms = sum(row["token_ms"][1:])
            fixed_ms = row["warm_wall_ms"] - post_first_ms
            remaining_ms = row["audio_seconds"] * 1000 - fixed_ms
            if remaining_ms > 0:
                required.append(post_first_ms / remaining_ms)
        measures["real_time_factor"]["post_first_decode_counterfactual"] = dict(
            fixed_time_exceeds_or_equals_audio=len(over_budget)-len(required),
            median_required_speedup_on_feasible=statistics.median(required) if required else None,
            over_budget_segments_recovered={str(factor): sum(speed <= factor for speed in required)
                                            for factor in (1.1, 1.25, 1.5, 2.0)},
        )
    return dict(utterances=len({row["id"] for row in rows}), requests=len(rows),
                stop_reasons=Counter(row["stop"] for row in rows), measures=measures)


def export(archive, requests, summary_file):
    logs, setup_by_log = indexed_logs(archive)
    rows = []
    seen = set()
    for line in (archive / "results.jsonl").read_text(encoding="utf-8-sig").splitlines():
        observation = json.loads(line)
        for segment in observation["segments"]:
            wav = segment["wav"]
            if wav in seen:
                raise ValueError(f"Duplicate segment {wav}")
            seen.add(wav)
            matches = [record for record in logs.get(wav, ())
                       if record["tokens"] == segment["tokens"] and record.get("stop") == segment["stop"]
                       and all(record.get(key) == segment.get(key) for key in (*STAGES, "profile"))]
            if not matches:
                raise ValueError(f"No matching raw token, stop and timing record for {wav}")
            row = matches[-1].copy()
            row.update(id=observation["id"], language=observation["language"], wav=wav,
                       utterance_reference=observation["reference"], prediction=segment["prediction"],
                       audio_seconds=(segment["end_frame"] - segment["start_frame"]) / 16000,
                       matching_log_records=len(matches))
            row.update({key: segment.get(key) for key in STAGES})
            if row["audio_seconds"] <= 0:
                raise ValueError(f"Non-positive segment duration for {wav}")
            warm_ms = row["warm_wall_ms"]
            row["real_time_factor"] = warm_ms / (1000 * row["audio_seconds"]) if warm_ms is not None else None
            profile = row.pop("profile", None)
            row.update(dict(zip(PROFILE, profile, strict=True)) if profile else dict.fromkeys(PROFILE))
            row.update(dict.fromkeys(UNAVAILABLE))
            rows.append(row)

    if not rows:
        raise ValueError("No accepted requests")
    summary = summarize(rows, (*STAGES, *PROFILE, *UNAVAILABLE, "real_time_factor"))
    setup_rows = []
    for log in sorted({row["log"] for row in rows}):
        values = setup_by_log[log]
        total = sum(values.values()) if len(values) == 2 else None
        setup_rows.append(dict(log=log, encoder_init_ms=values.get("encoder_init_ms"),
                               decoder_head_init_ms=values.get("init_ms"), summed_init_ms=total))
    summary["runner_setup"] = dict(
        scope="Once per selected batch process; encoder and decoder/head initialization, excluding OS launch",
        batches=setup_rows, measures=percentiles(setup_rows, ("encoder_init_ms", "decoder_head_init_ms", "summed_init_ms")))
    summary["percentile_method"] = "inclusive linear interpolation"
    summary["by_language"] = {
        language: summarize([row for row in rows if row["language"] == language], PERFORMANCE)
        for language in sorted({row["language"] for row in rows})
    }
    duration_ranges = (
        ("under_2_seconds", 0, 2),
        ("2_to_under_4_seconds", 2, 4),
        ("at_least_4_seconds", 4, float("inf")),
    )
    summary["by_segment_duration"] = {
        name: summarize([row for row in rows if lower <= row["audio_seconds"] < upper], PERFORMANCE)
        for name, lower, upper in duration_ranges
    }
    requests.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    summary_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Matched {len(rows)} requests in {summary['utterances']} utterances to raw runner logs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="directory with results.jsonl and batch-*.log")
    parser.add_argument("requests", type=Path, help="output JSONL")
    parser.add_argument("summary", type=Path, help="output summary JSON")
    args = parser.parse_args()

    export(args.archive, args.requests, args.summary)


if __name__ == "__main__":
    main()
