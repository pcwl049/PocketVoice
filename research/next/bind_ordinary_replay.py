"""Bind the verified R10 input schedule to an exact ordinary capacity trial."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import wave
from zipfile import ZipFile

from ordinary_native_replay_plan import RATE, TOTAL_SAMPLES, digest
from pv_next_eval import require


def bind(workload, pair_file, model_archive, model_receipt, pc_root=None):
    original = json.loads(workload.read_bytes())
    pair_bytes = pair_file.read_bytes()
    pair = json.loads(pair_bytes)
    require(original["pc_sha256"] == pair.get("baseline_pc_sha256", pair["pc"]["sha256"])
            and original["apk_sha256"] == pair["baseline_apk_sha256"],
            "The candidate is not paired with the original replay baseline")
    context = json.loads(model_receipt.read_bytes())
    require(context["archive_sha256"] == pair["model_archive"]["sha256"]
            and context["base_archive_sha256"] == original["model_import_sha256"]
            and context["candidate_apk_sha256"] == pair["baseline_apk_sha256"]
            and context["firmware"] == pair["firmware"], "The model context belongs to a different baseline or device")

    inputs = {}
    for name in ("wav", "timeline", "planned_minutes"):
        path = workload.parent / original[name]
        expected = original[name + "_sha256"]
        require(path.is_file() and digest(path) == expected, f"Replay input changed: {name}")
        inputs[name] = {"name": path.name, "sha256": expected}
    with wave.open(str(workload.parent / original["wav"]), "rb") as audio:
        require(audio.getparams()[:4] == (1, 2, RATE, TOTAL_SAMPLES), "Expected the fixed 60-minute PCM")

    apk = pair_file.parent / Path(pair["candidate_apk"]["path"].replace("\\", "/")).name
    pc = pc_root / Path(pair["pc"]["path"].replace("\\", "/")).name if pc_root else workload.parent / original["pc"]
    config = pc.parent / Path(pair["original_pc_config"]["path"].replace("\\", "/")).name
    artifacts = {}
    for key, path in (("pc", pc), ("candidate_apk", apk), ("model_archive", model_archive),
                      ("original_pc_config", config)):
        expected = pair[key]["sha256"]
        require(path.is_file() and digest(path) == expected, f"Candidate artifact changed: {key}")
        artifacts[key] = {"name": path.name, "sha256": expected}
    with ZipFile(model_archive) as archive:
        member = archive.getinfo("sensevoice/model.bin")
        with archive.open(member) as stream:
            require(member.file_size == context["context_bytes"]
                    and file_digest(stream, "sha256").hexdigest() == context["context_sha256"],
                    "The archived model context differs from its receipt")
    pc_package = pc.parent.parent
    pc_receipt = json.loads((pc_package / "ordinary-pair-verification.json").read_bytes())
    pc_archive = pc_package / pc_receipt["archive"]
    require(pc_receipt["pc_sha256"] == pair["pc"]["sha256"]
            and digest(pc_archive) == pc_receipt["archive_sha256"], "Archived PC package changed")
    if pair["pc"]["sha256"] != original["pc_sha256"]:
        require(pc_receipt.get("baseline_pc_sha256") == original["pc_sha256"],
                "Replacement PC archive is missing the original replay executable binding")
    with ZipFile(pc_archive) as archive:
        members = json.loads(archive.read("manifest.json"))["files"]
    pc_files = {name.removeprefix("PC/"): entry for name, entry in members.items() if name.startswith("PC/")}
    for name, entry in pc_files.items():
        path = pc.parent / name
        require(path.is_file() and path.stat().st_size == entry["size"] and digest(path) == entry["sha256"],
                f"Extracted PC runtime changed: {name}")
    capacity = pair["expected_advertised_capacity_samples"]
    require(type(capacity) is int and capacity > 0, "Missing positive trial capacity")

    return dict(scope="planned D-dev input for ordinary 1x replay", measurement_status="not_started",
                source_manifest_sha256=digest(workload), candidate_pair_sha256=sha256(pair_bytes).hexdigest(),
                inputs=inputs, artifacts=artifacts, pc_archive_sha256=pc_receipt["archive_sha256"],
                pc_runtime_files=pc_files, expected_advertised_capacity_samples=capacity,
                sample_rate=RATE, planned_samples=TOTAL_SAMPLES,
                model_context=dict(firmware=context["firmware"], producer_apk_sha256=context["candidate_apk_sha256"],
                                   sha256=context["context_sha256"], size=context["context_bytes"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", type=Path, required=True)
    parser.add_argument("--pair", type=Path, required=True)
    parser.add_argument("--model-archive", type=Path, required=True)
    parser.add_argument("--model-receipt", type=Path, required=True)
    parser.add_argument("--pc-root", type=Path, help="Root of the extracted replacement PC runtime")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = bind(args.workload, args.pair, args.model_archive, args.model_receipt, args.pc_root)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
