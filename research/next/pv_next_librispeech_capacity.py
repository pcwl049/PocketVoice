"""Compare fixed CPU decoding budgets on the frozen LibriSpeech development manifest."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import time

import numpy as np
import sherpa_onnx

from pv_next_eval import edits, normalize, require
from pv_next_itn_speech import DEVELOPMENT_MANIFESTS, ffmpeg_version
from pv_next_resampler_speech import EXPECTED_MODEL, decode, digest, local_speech
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap


QWEN_FILES = {
    "conv_frontend.onnx": "d22dc4423e0940e49884e903d2ea2f7e5567c14fc1aed97e4e26d6b8f208ef9e",
    "encoder.int8.onnx": "60748d3e6744a57c9c91e1b17424a6c2990567e8adceb0783940c03ed98fa9d9",
    "decoder.int8.onnx": "4f6885be5959ae26af3089d38ee7972c5fafbeeb1cf8d5e76eab6d8b61ca5771",
    "tokenizer/merges.txt": "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5",
    "tokenizer/tokenizer_config.json": "4942d005604266809309cabc9f4e9cb89ce855d59b14681fdc0e1cc62ea26c4c",
    "tokenizer/vocab.json": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
}
ARMS = ("sensevoice", "qwen512", "qwen1024")
PAIRS = (("qwen512", "qwen1024"), ("sensevoice", "qwen512"), ("sensevoice", "qwen1024"))
PROFILE = dict(provider="cpu", num_threads=2)
QWEN_PROFILE = dict(**PROFILE, decoding_method="greedy_search", max_new_tokens=128, temperature=1e-6,
                    top_p=0.8, seed=42, hotwords="")
BOOTSTRAP = dict(resamples=2000, seed=20261205)


def recognizer(arm, sensevoice, qwen):
    if arm == "sensevoice":
        return sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(sensevoice / "model.int8.onnx"), tokens=str(sensevoice / "tokens.txt"),
            language="auto", use_itn=False, **PROFILE)
    total = {"qwen512": 512, "qwen1024": 1024}[arm]
    return sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
        str(qwen / "conv_frontend.onnx"), str(qwen / "encoder.int8.onnx"), str(qwen / "decoder.int8.onnx"),
        str(qwen / "tokenizer"), max_total_len=total, **QWEN_PROFILE)


def describe(rows):
    words = sum(row["reference_words"] for row in rows)
    comparison = {}
    for before, after in PAIRS:
        totals = defaultdict(lambda: [0, 0, 0])
        for row in rows:
            group = totals[row["reader"]]
            group[0] += row["arms"][before]["word_edits"]
            group[1] += row["arms"][after]["word_edits"]
            group[2] += row["reference_words"]
        paired = paired_cluster_bootstrap(
            [ClusterTotals(reader, a, n, b, n) for reader, (a, b, n) in totals.items()], **BOOTSTRAP)
        comparison[after + "_minus_" + before] = dict(
            delta_pp=paired.point_difference_pp, interval_pp=[paired.ci_low_pp, paired.ci_high_pp],
            fewer_edits=sum(row["arms"][after]["word_edits"] < row["arms"][before]["word_edits"] for row in rows),
            more_edits=sum(row["arms"][after]["word_edits"] > row["arms"][before]["word_edits"] for row in rows),
        )
    by_arm = {}
    for arm in ARMS:
        errors = sum(row["arms"][arm]["word_edits"] for row in rows)
        by_arm[arm] = dict(word_edits=errors, wer=errors / words,
                           empty=sum(not row["arms"][arm]["nonempty"] for row in rows))
    return dict(utterances=len(rows), readers=len({row["reader"] for row in rows}),
                reference_words=words, arms=by_arm, comparisons=comparison)


def run(speech, pilot, sensevoice, qwen, out):
    manifest = digest(speech / "manifest.jsonl")
    require(manifest == DEVELOPMENT_MANIFESTS["librispeech"], "Frozen LibriSpeech development membership changed")
    for folder, expected in ((sensevoice, EXPECTED_MODEL), (qwen, QWEN_FILES)):
        require(all(digest(folder / leaf) == target for leaf, target in expected.items()), "Model bytes changed")
    old = json.loads(pilot.read_bytes())
    require(old["manifest_sha256"] == manifest and len(old["selected"]) == 20 and len(set(old["readers"])) == 10,
            "Windows historical pilot does not bind the same cohort")
    pilot_ids = {row["uid"] for row in old["selected"]}
    pilot_readers = {"librispeech:reader:" + reader for reader in old["readers"]}
    sources = list(local_speech(speech, "english", "WER"))
    require(len(sources) == len({item[0] for item in sources}) == 100
            and len({item[3] for item in sources}) == 40, "Expected the fixed LibriSpeech development cohort")
    rows = []
    for uid, _, _, reader, ref, pcm in sources:
        key = uid.rsplit(":", 1)[-1]
        subset = "additional_pilot_reader" if reader in pilot_readers else "other_dev_readers"
        if key in pilot_ids:
            require(reader in pilot_readers, "Historical pilot utterance belongs to an unexpected reader")
            subset = "historical_pilot"
        rows.append(dict(id=uid, reader=reader, subset=subset, pcm_sha256=sha256(pcm).hexdigest(),
                         samples=len(pcm) // 2, reference_words=len(normalize(ref, "WER")), arms={}))
    cohorts = Counter(row["subset"] for row in rows)
    require(cohorts["historical_pilot"] == 20 and all(row["reference_words"] > 0 for row in rows),
            "Development subsets or references differ from the plan")
    out.mkdir()
    plan = dict(
        scope="English development only, CPU correct-boundary input",
        primary_comparison="qwen1024 minus qwen512 on other_dev_readers",
        scoring="frozen WER normalization; paired bootstrap by reader",
        manifest_sha256=manifest, windows_pilot_selection_sha256=digest(pilot), subsets=cohorts,
        bootstrap=BOOTSTRAP, arm_order=ARMS, sherpa_onnx_version=sherpa_onnx.__version__,
        ffmpeg_version=ffmpeg_version(), sensevoice=dict(**PROFILE, itn=False, language="auto", files=EXPECTED_MODEL),
        qwen=dict(**QWEN_PROFILE, max_total_len=dict(qwen512=512, qwen1024=1024), files=QWEN_FILES),
    )
    (out / "preregistered.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    for arm in ARMS:
        model = recognizer(arm, sensevoice, qwen)
        for index, (row, (_, _, _, _, ref, pcm)) in enumerate(zip(rows, sources, strict=True), start=1):
            audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            before = time.perf_counter_ns()
            text = decode(model, audio)
            elapsed = time.perf_counter_ns() - before
            sub, delete, insert = edits(normalize(ref, "WER"), normalize(text, "WER"))
            row["arms"][arm] = dict(word_edits=sub + delete + insert, deletions=delete, nonempty=bool(text.strip()),
                                    text_sha256=sha256(text.encode("utf-8")).hexdigest(), decode_elapsed_ns=elapsed)
            if index % 25 == 0:
                print(f"{arm}: {index}/{len(rows)} clips", flush=True)
        del model
    results = {"all_development": describe(rows)}
    for subset in cohorts:
        results[subset] = describe([row for row in rows if row["subset"] == subset])
    report = dict(plan=plan, results=results, observations=rows)
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("speech", "pilot", "sensevoice", "qwen", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    run(args.speech, args.pilot, args.sensevoice, args.qwen, args.out)


if __name__ == "__main__":
    main()
