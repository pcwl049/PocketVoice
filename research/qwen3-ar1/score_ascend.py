"""Score matched PocketVoice and BF16 hypotheses on the same ASCEND test manifest."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import unicodedata

METRICS = {"zh": "CER", "en": "WER", "mixed": "MER"}


def units(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return re.findall(r"[a-z0-9]+|[\u3400-\u9fff]", normalized)


def edit_distance(reference, prediction):
    prev = list(range(len(prediction) + 1))
    for i, want in enumerate(reference, 1):
        row = [i]
        for j, got in enumerate(prediction, 1):
            row.append(min(prev[j] + 1, row[j-1] + 1, prev[j-1] + int(want != got)))
        prev = row
    return prev[-1]


def segments(row):
    return [(s["wav"], s["start_frame"], s["end_frame"]) for s in row["segments"]]


def read_results(file, official):
    rows = {}
    with file.open(encoding="utf-8") as source:
        for line in source:
            observation = json.loads(line)
            key = observation["id"]
            if key not in official or key in rows:
                raise ValueError(f"Unknown or duplicate ID {key}: {file}")
            sample = official[key]
            if (sample["transcription"], sample["language"], segments(sample)) != (
                observation["reference"], observation["language"], segments(observation)
            ):
                raise ValueError(f"Reference or segmentation mismatch for ID {key}: {file}")
            ref = units(observation["reference"])
            edit = edit_distance(ref, units(observation["prediction"]))
            for name, value in (("units", len(ref)), ("edits", edit)):
                if name in observation and observation[name] != value:
                    raise ValueError(f"Stored {name} differs for ID {key}: {file}")
            rows[key] = dict(units=len(ref), edits=edit, status=[s["stop"] for s in observation["segments"]])
    return rows


def summarize(ids, htp, bf16):
    ref_units = sum(htp[key]["units"] for key in ids)
    htp_edits = sum(htp[key]["edits"] for key in ids)
    bf16_edits = sum(bf16[key]["edits"] for key in ids)
    return {
        "clips": len(ids),
        "units": ref_units,
        "htp_edits": htp_edits,
        "bf16_edits": bf16_edits,
        "htp_percent": 100 * htp_edits / ref_units if ref_units else None,
        "bf16_percent": 100 * bf16_edits / ref_units if ref_units else None,
        "htp_minus_bf16_pp": 100 * (htp_edits - bf16_edits) / ref_units if ref_units else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "htp", "bf16", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    official = {r["id"]: r for r in manifest["rows"]}
    if len(official) != len(manifest["rows"]) or not official:
        raise ValueError("Missing or duplicate manifest IDs")
    for sample in official.values():
        split = segments(sample)
        if sample["language"] not in METRICS or not split or split[0][1] != 0:
            raise ValueError(f"Invalid manifest row {sample['id']}")
        end = 0
        for _, start, stop in split:
            if start != end or stop <= start:
                raise ValueError(f"Non-contiguous PCM segments: {sample['id']}")
            end = stop
    htp = read_results(args.htp, official)
    bf16 = read_results(args.bf16, official)
    paired = sorted(htp.keys() & bf16.keys())
    eos = [key for key in paired if set(htp[key]["status"] + bf16[key]["status"]) == {"eos"}]
    report = {
        "dataset": manifest["dataset"],
        "dataset_revision": manifest["dataset_revision"],
        "split": manifest["split"],
        "segmentation": manifest["segmentation"],
        "planned": len(official),
        "htp_coverage": len(htp),
        "bf16_coverage": len(bf16),
        "missing_ids": sorted(official.keys() - set(paired)),
        "segment_stop": {
            name: Counter(status for row in data.values() for status in row["status"])
            for name, data in (("htp", htp), ("bf16", bf16))
        },
        "ids_with_non_eos": sorted(set(paired) - set(eos)),
        "paired_all": summarize(paired, htp, bf16),
        "paired_eos_only": summarize(eos, htp, bf16),
        "paired_by_language": {
            lang: dict(metric=metric, **summarize([k for k in paired if official[k]["language"] == lang], htp, bf16))
            for lang, metric in METRICS.items()
        },
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Paired ASCEND coverage {len(paired)}/{len(official)}")
    return int(len(paired) != len(official))


if __name__ == "__main__":
    raise SystemExit(main())
