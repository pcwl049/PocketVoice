"""Compare Qwen CPU token budgets with whole and FireRed-derived long development input."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
import sherpa_onnx

from pv_next_eval import edits, normalize, require
from pv_next_itn_speech import ffmpeg_version
from pv_next_librispeech_capacity import BOOTSTRAP, QWEN_FILES, QWEN_PROFILE, recognizer
from pv_next_resampler_speech import decode, digest, local_speech
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap
from pv_next_vad_capacity_probe import build_chunks, read_plan


MANIFEST = "9d8d123767af84246534befcf435b0a96c0df8da5997a1ce9cf2f7c544a4de6e"
VAD_FILES = {
    "cmvn.ark": "c87f6f13edf0f0ec7535ddfc9cc3387d9268cb234b70182d566c5e2edf3ca473",
    "fireredvad_stream_vad_with_cache.onnx": "b987a85a744d909361431445116a57b69604a7d28e2250d40890e5a689f21b0a",
}
BUDGETS = (512, 1024)
INPUTS = ("whole", "firered")


def generate_windows(planner, vad, sources, out, *, trim_forced_split=False):
    raw_plan = out / "firered-plan.txt"
    with TemporaryDirectory(dir=out) as tmp:
        pcm, ends = Path(tmp) / "audio.pcm", Path(tmp) / "ends.txt"
        offsets, position = [], 0
        with pcm.open("xb") as target:
            for item in sources:
                data = item[-1]
                target.write(data)
                position += len(data) // 2
                offsets.append(position)
        ends.write_text(f"{position}\n" + "".join(f"{end}\n" for end in offsets), encoding="ascii")
        with raw_plan.open("xb") as target, (out / "firered-stderr.log").open("xb") as log:
            command = [planner.resolve(), vad.resolve(), pcm.resolve(), ends.resolve(), "160000"]
            if trim_forced_split:
                command.append("--trim-forced-split-padding")
            subprocess.run(command, stdout=target, stderr=log, check=True, timeout=300)
    coverage, windows, chunks = read_plan(raw_plan, sources, 160000)
    for i, item in enumerate(sources):
        audio = item[-1]
        n = len(audio) // 2
        require(coverage[i] == [n, n - 320 - n % 160], "Incomplete FireRed input coverage")
        uncapped = build_chunks(audio, chunks[i, 0], 0)
        require(bool(windows[i]) == bool(uncapped)
                and b"".join(uncapped) == b"".join(build_chunks(audio, chunks[i, 160000], 160000)),
                "The planner changed input beyond the request boundaries")
        yield windows[i], uncapped


def summarize(rows):
    outcomes = {}
    for form in INPUTS:
        paired = paired_cluster_bootstrap([
            ClusterTotals(row["reader"], row["scores"][form]["512"]["word_edits"], row["reference_words"],
                          row["scores"][form]["1024"]["word_edits"], row["reference_words"]) for row in rows
        ], **BOOTSTRAP)
        outcomes[form] = dict(wer_512=paired.baseline_rate, wer_1024=paired.candidate_rate,
                              delta_pp=paired.point_difference_pp, interval_pp=[paired.ci_low_pp, paired.ci_high_pp],
                              differing_outputs=sum(row["scores"][form]["512"]["text_sha256"]
                                                    != row["scores"][form]["1024"]["text_sha256"] for row in rows))
    return outcomes


def run(speech, qwen, planner, vad, out):
    manifest = digest(speech / "manifest.jsonl")
    require(manifest == MANIFEST, "Frozen long LibriSpeech development membership changed")
    for folder, expected in ((qwen, QWEN_FILES), (vad, VAD_FILES)):
        require(all(digest(folder / leaf) == target for leaf, target in expected.items()), "Model bytes changed")
    sources = list(local_speech(speech, "english", "WER"))
    require(len(sources) == len({row[3] for row in sources}) == 16
            and all(320000 <= len(row[-1]) // 2 <= 560000 for row in sources), "Unexpected long development cohort")
    out.mkdir()
    plan = dict(scope="long English D-dev; Debian CPU decode and production-derived offline windows",
                primary="paired total-budget effect, separately for whole and FireRed-derived audio",
                manifest_sha256=manifest, planner_sha256=digest(planner), qwen_files_sha256=QWEN_FILES,
                vad_files_sha256=VAD_FILES, qwen=QWEN_PROFILE, total_budgets=BUDGETS, input_arms=INPUTS,
                qwen_cpu_advertised_sample_limit=0, bootstrap=BOOTSTRAP,
                sherpa_onnx_version=sherpa_onnx.__version__, ffmpeg_version=ffmpeg_version())
    (out / "preregistered.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    source_windows = list(generate_windows(planner, vad, sources, out))
    rows = []
    for (uid, _, _, reader, ref, pcm), (windows, chunks) in zip(sources, source_windows, strict=True):
        rows.append(dict(id=uid, reader=reader, samples=len(pcm) // 2, pcm_sha256=sha256(pcm).hexdigest(),
                         reference_words=len(normalize(ref, "WER")), firered_windows=windows,
                         firered_requests=[dict(samples=len(chunk) // 2, pcm_sha256=sha256(chunk).hexdigest())
                                           for chunk in chunks], scores={name: {} for name in INPUTS}))
    for budget in BUDGETS:
        model = recognizer(f"qwen{budget}", None, qwen)
        for (source, (_, chunks), row) in zip(sources, source_windows, rows, strict=True):
            ref, audio = source[-2:]
            for form, inputs in zip(INPUTS, ([audio], chunks), strict=True):
                text = " ".join(decode(model, np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768)
                                for pcm in inputs).strip()
                sub, delete, insert = edits(normalize(ref, "WER"), normalize(text, "WER"))
                row["scores"][form][str(budget)] = dict(word_edits=sub + delete + insert, deletions=delete,
                                                       text_sha256=sha256(text.encode("utf-8")).hexdigest(),
                                                       nonempty=bool(text))
        del model
        print(f"Qwen {budget}: {len(rows)} whole and corresponding FireRed-derived inputs decoded", flush=True)
    report = dict(plan=plan, outcomes=summarize(rows), observations=rows)
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["outcomes"], indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("speech", "qwen", "planner", "vad", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    run(args.speech, args.qwen, args.planner, args.vad, args.out)


if __name__ == "__main__":
    main()
