"""Prepare an anonymous, targeted positive-speech packet for development ITN review."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import secrets
import wave

import numpy as np
import sherpa_onnx

from pv_next_eval import require
from pv_next_itn_speech import DEVELOPMENT_MANIFESTS, ffmpeg_version
from pv_next_resampler_speech import EXPECTED_MODEL, decode, digest, local_speech


def save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("speech-report", "model", "aishell", "librispeech", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--custodian-mapping", type=Path, required=True)
    args = parser.parse_args()
    raw = args.speech_report.read_bytes()
    study = json.loads(raw)
    saved = {row["id"]: row for row in study["observations"]
             if row["language"] in {"mandarin", "english"}
             and (row["on"]["visible_ascii_digits"] or row["off"]["visible_ascii_digits"] or row["on"].get("literal"))}
    settings = study["settings"]
    require(saved and settings["model_sha256"] == EXPECTED_MODEL
            and settings["sherpa_onnx_version"] == sherpa_onnx.__version__
            and settings["ffmpeg_version"] == ffmpeg_version()
            and settings["manifests_sha256"] == DEVELOPMENT_MANIFESTS
            and all(digest(args.model / leaf) == value for leaf, value in EXPECTED_MODEL.items()),
            "Missing numeric candidates or changed SenseVoice model")
    require(all(digest(folder / "manifest.jsonl") == settings["manifests_sha256"][name]
                for name, folder in (("aishell", args.aishell), ("librispeech", args.librispeech))),
            "Development manifests changed")
    require(not args.custodian_mapping.resolve().is_relative_to(args.out.resolve()) and not args.custodian_mapping.exists(),
            "Custodian mapping must be a new file outside the reviewer packet")
    sources = {clip[0]: clip for clips in (local_speech(args.aishell, "mandarin", "CER"),
                                         local_speech(args.librispeech, "english", "WER"))
               for clip in clips if clip[0] in saved}
    require(sources.keys() == saved.keys(), "A targeted positive D-dev clip is missing")
    for uid, (_, _, _, _, ref, pcm) in sources.items():
        row = saved[uid]
        require(row["samples"] == len(pcm) // 2 and row["pcm_sha256"] == sha256(pcm).hexdigest()
                and row["reference_sha256"] == sha256(ref.encode("utf-8")).hexdigest(),
                "PCM or reference differs from the development study")
    texts = {uid: {} for uid in sources}
    for name, use_itn in (("on", True), ("off", False)):
        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(args.model / "model.int8.onnx"), tokens=str(args.model / "tokens.txt"),
            provider="cpu", num_threads=2, language="auto", use_itn=use_itn)
        for uid, (_, _, _, _, _, pcm) in sources.items():
            text = decode(recognizer, np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768)
            require(sha256(text.encode("utf-8")).hexdigest() == saved[uid][name]["text_sha256"],
                    "Re-decode differs from development study")
            texts[uid][name] = text
        del recognizer
    args.out.mkdir()
    study_sha = sha256(raw).hexdigest()
    assignments = {}
    for reviewer in ("review_a", "review_b"):
        folder = args.out / reviewer
        folder.mkdir()
        review, assignment = [], {}
        for uid, (_, _, _, _, _, pcm) in sources.items():
            key = secrets.token_hex(10)
            order = ("on", "off") if secrets.randbelow(2) else ("off", "on")
            with wave.open(str(folder / f"{key}.wav"), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wav.writeframes(pcm)
            review.append(dict(case_id=key, wav=f"{key}.wav", text_a=texts[uid][order[0]], text_b=texts[uid][order[1]],
                               a_preserves_spoken_values="pending", b_preserves_spoken_values="pending",
                               a_preserves_polarity="pending", b_preserves_polarity="pending"))
            assignment[key] = dict(source_id=uid, text_a_arm=order[0], text_b_arm=order[1],
                                   pcm_sha256=sha256(pcm).hexdigest())
        (folder / "README.md").write_text(
            "# 开发语音的数字与极性复核\n\n"
            "先听录音，再分别判断 A 和 B 是否保留说出的数值、单位、时间与肯否含义。"
            "填写 yes、no 或 uncertain；录音没有相应内容时填 not_present。"
            "相同含义的数字写法均可接受。音频来自本地开发用 AISHELL-1 和 LibriSpeech，"
            "仅供本轮内部复核。此包为诊断性样本。\n", encoding="utf-8")
        save(folder / "observations.json", dict(observer_id="", entries=sorted(review, key=lambda item: item["case_id"])))
        assignments[reviewer] = assignment
    save(args.custodian_mapping, dict(scope="targeted development only", speech_report_sha256=study_sha,
                                                   cases=len(saved), assignments=assignments))
    print(f"Prepared {len(saved)} targeted development clips per reviewer")


if __name__ == "__main__":
    main()
