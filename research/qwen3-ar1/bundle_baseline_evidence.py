"""Package the two frozen ASCEND baselines, BF16 controls and resource replays."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from export_baseline_timings import export


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def indexed(path, key):
    result = {}
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            row = json.loads(line)
            if row[key] in result:
                raise ValueError(f"Duplicate {key} in {path}")
            result[row[key]] = row
    return result


def dsp_heap_receipt(directory):
    receipts = read(directory / "summary.json")
    report = {}
    for model in ("06", "17"):
        source = receipts[model]
        log = (directory / f"{model}.log").read_text(encoding="utf-8-sig")
        rows = [line.split(",") for line in log.splitlines()]
        events = []
        for row in rows:
            if row[0] == "dsp_profile" and row[2].startswith("DSP:"):
                _, phase, tag, kind, unit, value = row
                events.append(dict(phase=phase, tag=tag, type=int(kind), unit=int(unit), value=int(value)))
        labels = [(e["phase"], e["tag"], e["type"], e["unit"]) for e in events]
        expected = [("load", "DSP:before_context_created", 100, 2),
                    ("free", "DSP:after_context_freed", 500, 2)]
        freed = [int(r[1]) for r in rows if r[0] == "dsp_heap_context_free"]
        exits = [int(r[1]) for r in rows if r[0] == "runner_exit_code"]
        wavs = [r[1] for r in rows if r[0] == "wav"]
        if (labels != expected or events != source["events"] or freed != source["free_statuses"]
                or freed != [0] * 10 or exits != [0] or source["returncode"] != 0 or wavs != [source["wav"]]):
            raise ValueError(f"Invalid DSP heap endpoint receipt for model {model}")
        report[model] = dict(wav=wavs[0], before_first_context_bytes=events[0]["value"],
                             after_final_context_bytes=events[1]["value"], contexts_freed=len(freed),
                             inference_private_heap_peak_bytes=None)
    return report


def build(root, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        write_archive(root, output, Path(tmp))


def write_archive(root, output, work):
    manifest = root / "ascend-test/manifest.json"
    resources = root / "resource-full-20261201"
    replay = root / "followup-20261201-123202"
    spec = read(resources / "run-spec.json")
    if hashlib.sha256(manifest.read_bytes()).hexdigest() != spec["manifest_sha256"]:
        raise ValueError("Resource replay and ASCEND manifest differ")
    dataset = read(manifest)
    clips = dataset["rows"]
    ids = {c["id"] for c in clips}
    wavs = {s["wav"] for c in clips for s in c["segments"]}
    if (len(clips), len(ids), len(wavs), sum(len(c["segments"]) for c in clips)) != (1315, 1315, 1410, 1410):
        raise ValueError("Unexpected official split or segmentation")
    files = {manifest, resources / "run-spec.json", root / "phone-asset-sha256.json", root / "ascend-paired-summary.json"}
    heap = replay / "dsp-heap-profile"
    heap_report = dsp_heap_receipt(heap)
    files.update(heap / name for name in ("06.log", "17.log", "summary.json"))
    inventory_file = root / "ascend-test-inventory.jsonl"
    inventory_summary = root / "ascend-test-inventory.json"
    inventory = indexed(inventory_file, "id")
    if set(inventory) != ids or read(inventory_summary)["source_revision"] != dataset["dataset_revision"]:
        raise ValueError("Source inventory differs from the frozen ASCEND split")
    split_clips = long_clips = total_frames = 0
    for clip in clips:
        source = inventory[clip["id"]]
        end = 0
        for part in clip["segments"]:
            if part["start_frame"] != end or part["end_frame"] <= end:
                raise ValueError(f"Gap or overlap in {clip['id']}")
            end = part["end_frame"]
        if (end != round(source["duration_seconds"] * 16000) or
                (source["language"], source["transcription"]) != (clip["language"], clip["transcription"])):
            raise ValueError(f"Source duration or labels differ at {clip['id']}")
        total_frames += end
        split_clips += len(clip["segments"]) > 1
        long_clips += end > 8 * 16000
    files.update((inventory_file, inventory_summary))
    index = []
    generated = []
    for model, size in (("06", "0.6"), ("17", "1.7")):
        htp = root / f"ascend-htp-{model}/results.jsonl"
        bf16 = root / f"bf16-{size}-all-cpu.jsonl"
        timings = work / f"baseline-timings-{model}.jsonl"
        export(htp.parent, timings, timings.with_suffix(".json"))
        generated.extend((timings, timings.with_suffix(".json")))
        sampled = replay / f"resource-{model}.jsonl"
        files.update((htp, bf16, sampled,
                      replay / f"resource-{model}-summary.json", resources / f"{model}-summary.json",
                      root / f"portable-score-{model}.json"))
        target, reference = indexed(htp, "id"), indexed(bf16, "id")
        timing, resource = indexed(timings, "wav"), indexed(sampled, "wav")
        if set(target) != ids or set(reference) != ids or set(resource) != wavs or set(timing) != wavs:
            raise ValueError(f"Incomplete model {model}")
        for clip in clips:
            key = clip["id"]
            for utterance in (reference[key], target[key]):
                if (utterance["language"], utterance["reference"]) != (clip["language"], clip["transcription"]):
                    raise ValueError(f"Reference or language differs at {key}")
            for part, h, b in zip(clip["segments"], target[key]["segments"], reference[key]["segments"], strict=True):
                name = part["wav"]
                t, r = timing[name], resource[name]
                if any(row[field] != part[field] for row in (h, b) for field in ("wav", "start_frame", "end_frame")):
                    raise ValueError(f"Segment boundaries differ at {name}")
                if any(row["id"] != key or row["tokens"] != h["tokens"] or row["stop"] != h["stop"]
                       or row["prediction"] != h["prediction"] for row in (t, r)):
                    raise ValueError(f"Resource/timing identity differs at {name}")
                if t["log"] != r["frozen_timing_log"]:
                    raise ValueError(f"Frozen timing log differs at {name}")
                original_log = htp.parent / t["log"]
                sampled_log = resources / r["replay_raw_log"]
                files.update((original_log, sampled_log, resources / r["replay_batch"]))
                index.append(dict(model=model, id=key, **part, language=clip["language"],
                                  reference=clip["transcription"], bf16=b, frozen_htp=t, resource_replay=r))
    cover = root / "ascend-htp-06-head-cover-formal"
    files.update(cover / f for f in ("results.jsonl", "paired-audit.json", "progress.json", "run.json"))
    batches = sorted(cover.glob("batch-*.json"))
    if len(batches) != 165:
        raise ValueError("Incomplete alternative Head batch archive")
    for batch in batches:
        files.update((batch, cover / read(batch)["raw"]))
    built = work / "baseline.zip"
    with ZipFile(built, "w", compression=ZIP_DEFLATED, compresslevel=6) as z:
        for file in generated:
            z.write(file, file.name)
        for file in sorted(files):
            z.write(file, file.relative_to(root).as_posix())
        here = Path(__file__).resolve().parent
        for filename in ("baseline-manifest.json", "replay_frozen.py", "score_ascend.py", "export_baseline_timings.py",
                         "merge_baseline_resources.py", "bundle_baseline_evidence.py"):
            z.write(here / filename, "tools/" + filename)
        z.writestr("requests.jsonl", "".join(json.dumps(row, ensure_ascii=False)+"\n" for row in index))
        coverage = {}
        for model in ("06", "17"):
            runs = [row["resource_replay"] for row in index if row["model"] == model]
            coverage[model] = dict(utterances=len(ids), segments=len(runs),
                split_utterances=split_clips, original_over_8s=long_clips, source_pcm_frames=total_frames,
                graph_counts=sum(bool(r["graph_calls"]) for r in runs),
                process_cpu=sum(r["request_usage"].get("user_cpu_us") is not None and
                                r["request_usage"].get("system_cpu_us") is not None for r in runs),
                process_lifetime_rss=sum(r["request_usage"].get("process_lifetime_peak_rss_kib") is not None
                                         for r in runs),
                nearby_thermal=sum(r["nearest_device_thermal_sample"] is not None for r in runs))
        z.writestr("dsp-heap-endpoints.json", json.dumps(heap_report, indent=2)+"\n")
        z.writestr("coverage.json", json.dumps(coverage, indent=2)+"\n")
        z.writestr("README.txt", (
            "SM8735 HTP v73 / QAIRT 2.52.1 / ASCEND test / 128 slots / Nominal\n"
            "requests.jsonl: 1410 segments per model. reference is the full utterance transcript.\n"
            "ascend-test-inventory.jsonl supplies original clip durations; coverage.json counts covered PCM frames.\n"
            "bf16, frozen_htp and resource_replay are three separate runs. Frozen timing nulls are unmeasured.\n"
            "dsp-heap-endpoints.json reports DSP total heap before creation and after release; inference peak is unmeasured.\n"
            "Resource RSS is the process lifetime high-water mark; thermal samples are nearby in time.\n"
            "Original and replay logs live in ascend-htp-{model}/ and resource-full-20261201/.\n"
            "baseline-timings-{model}.json gives segment P50/P95/P99, first token, and real-time factors.\n"
            "portable-score-{model}.json gives accuracy by language and coverage; resource summaries are in followup-*/.\n"
            "ascend-htp-06-head-cover-formal/ is a separate changed Head. Its timings/resources are not pooled.\n"
            "Offline, in the extracted directory, rebuild the archive with:\n"
            "  python tools/bundle_baseline_evidence.py . rebuilt.zip\n"
            "To recompute just the two per-request timing exports:\n"
            "  python tools/export_baseline_timings.py ascend-htp-06 check-06.jsonl check-06.json\n"
            "  python tools/export_baseline_timings.py ascend-htp-17 check-17.jsonl check-17.json\n"
            "Compare the JSON contents against baseline-timings-06 and baseline-timings-17 respectively.\n"
            "For hardware replay supply the matching assets and WAVs; use tools/replay_frozen.py --help.\n"
            "Original per-batch device invocations are in the runner_command lines of the frozen logs.\n"
            "runner_setup in the timing summary counts encoder and decoder/head initialization once per batch.\n"
            "This local evidence package excludes audio, model binaries and SDK payloads.\n"))
    with ZipFile(built) as z:
        if z.testzip() is not None:
            raise ValueError("Archive CRC check failed")
    built.replace(output)
    print(f"{len(index)} joined requests, {len(files)} source files, {output.stat().st_size} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_root", type=Path)
    parser.add_argument("output_zip", type=Path)
    args = parser.parse_args()
    build(args.archive_root, args.output_zip)
