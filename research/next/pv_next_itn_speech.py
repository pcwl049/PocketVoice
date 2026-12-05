"""Compare SenseVoice ITN settings on frozen, already used development speech."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import unicodedata

import numpy as np
import sherpa_onnx

from pv_next_eval import edits, normalize, require
from pv_next_resampler_speech import EXPECTED_MODEL, decode, digest, local_speech, mixed_speech
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap


ZH_DIGITS = "零一二三四五六七八九〇"
DIGITS = str.maketrans(ZH_DIGITS, "01234567890")
LITERALS = {"four_digit_year": re.compile(rf"(?<![0-9{ZH_DIGITS}])([0-9{ZH_DIGITS}]{{4}})\s*年"),
            "explicit_negation": re.compile(r"不能|没有|无法|不会|并非|不是|不得|未能")}
ARMS = ("on", "off")
DEVELOPMENT_MANIFESTS = {
    "aishell": "e64c995b11c40f66d54138481ab58982e336e7d60210a9a6647764a73b610023",
    "librispeech": "21b5d864f08e45845e6cff0b8592adfde64f8410dc70d625e1111cf9d6a61371",
    "ascend": "50f2fc12c9de1cf9b74c094e5c1e59542f431d278b2829b86c518ce8bd763292",
}


def ffmpeg_version():
    return subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=True,
                          timeout=10).stdout.splitlines()[0]


def extract(text, pattern):
    normalized = unicodedata.normalize("NFKC", text)
    normalized = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", normalized)
    return Counter(token.translate(DIGITS) for token in pattern.findall(normalized))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "aishell", "librispeech", "ascend-manifest", "ascend-validation", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    require(all(digest(args.model / leaf) == expected for leaf, expected in EXPECTED_MODEL.items()),
            "Development SenseVoice assets changed")
    manifests = dict(aishell=digest(args.aishell / "manifest.jsonl"),
                     librispeech=digest(args.librispeech / "manifest.jsonl"), ascend=digest(args.ascend_manifest))
    require(manifests == DEVELOPMENT_MANIFESTS, "Frozen ITN development manifests changed")
    sources = [*local_speech(args.aishell, "mandarin", "CER"), *local_speech(args.librispeech, "english", "WER"),
               *mixed_speech(args.ascend_manifest, args.ascend_validation)]
    expected = Counter({"mandarin": 80, "english": 100, "mixed": 48})
    require(Counter(item[1] for item in sources) == expected and len({item[0] for item in sources}) == 228,
            "Development speech does not match the frozen 228-clip plan")
    args.out.mkdir()
    settings = dict(model_sha256=EXPECTED_MODEL, sample_rate=16000, provider="cpu", cpu_threads=2, language="auto",
                    use_itn=dict(on=True, off=False), cohort=expected, sherpa_onnx_version=sherpa_onnx.__version__,
                    manifests_sha256=manifests, ffmpeg_version=ffmpeg_version(),
                    literal_patterns={key: value.pattern for key, value in LITERALS.items()},
                    bootstrap_resamples=2000, bootstrap_seed=20261204)
    (args.out / "preregistered.json").write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    rows = [dict(id=uid, language=language, metric=metric, group=group, samples=len(pcm) // 2,
                 pcm_sha256=sha256(pcm).hexdigest(), reference_sha256=sha256(ref.encode("utf-8")).hexdigest())
            for uid, language, metric, group, ref, pcm in sources]
    literal = {name: Counter() for name in LITERALS}
    for arm in ARMS:
        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(args.model / "model.int8.onnx"), tokens=str(args.model / "tokens.txt"),
            provider="cpu", num_threads=2, language="auto", use_itn=arm == "on")
        for index, (result, (_, language, metric, _, reference, pcm)) in enumerate(zip(rows, sources, strict=True)):
            ref = normalize(reference, metric)
            require(ref, "Empty development reference")
            audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            predicted = decode(recognizer, audio)
            result["reference_units"] = len(ref)
            result[arm] = dict(errors=sum(edits(ref, normalize(predicted, metric))),
                               nonempty=bool(predicted.strip()), visible_ascii_digits=bool(re.search(r"[0-9]", predicted)),
                               text_sha256=sha256(predicted.encode("utf-8")).hexdigest())
            if language == "mandarin":
                matches = {}
                for name, pattern in LITERALS.items():
                    expected_tokens = extract(reference, pattern)
                    if sum(expected_tokens.values()) != 1:
                        continue
                    matches[name] = extract(predicted, pattern) == expected_tokens
                    literal[name][arm + "_exact"] += matches[name]
                    if arm == "on":
                        literal[name]["opportunities"] += 1
                    else:
                        literal[name]["added_off_errors"] += result["on"]["literal"][name] and not matches[name]
                        literal[name]["removed_off_errors"] += matches[name] and not result["on"]["literal"][name]
                result[arm]["literal"] = matches
            if (index + 1) % 60 == 0:
                print(f"ITN {arm}: {index + 1}/{len(sources)} clips", flush=True)
        del recognizer
    metrics = {}
    for language in expected:
        selected = [row for row in rows if row["language"] == language]
        totals = defaultdict(lambda: [0, 0, 0])
        for row in selected:
            values = totals[row["group"]]
            values[0] += row["on"]["errors"]
            values[1] += row["off"]["errors"]
            values[2] += row["reference_units"]
        paired = paired_cluster_bootstrap([ClusterTotals(key, a, n, b, n) for key, (a, b, n) in totals.items()],
                                         resamples=2000, seed=20261204)
        metrics[language] = dict(metric=selected[0]["metric"], clips=len(selected), clusters=paired.n_clusters,
                                 rates={"on": paired.baseline_rate, "off": paired.candidate_rate},
                                 error_delta_pp=paired.point_difference_pp, ci_pp=[paired.ci_low_pp, paired.ci_high_pp],
                                 ascii_digit_outputs={arm: sum(row[arm]["visible_ascii_digits"] for row in selected)
                                                      for arm in ARMS},
                                 nonempty={arm: sum(row[arm]["nonempty"] for row in selected) for arm in ARMS})
    summary = dict(scope="development CPU literal scoring, not critical-content adjudication",
                   settings=settings, language=metrics, mandarin_literal=literal, observations=rows)
    (args.out / "report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(dict(language=metrics, mandarin_literal=literal), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
