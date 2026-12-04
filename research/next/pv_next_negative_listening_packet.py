"""Prepare independent, local listening packets for the frozen non-target candidates."""
import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import shutil
import wave

from pv_next_eval import require


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def prepare(inputs, out):
    original = (inputs / "manifest.json").read_bytes()
    manifest_sha = sha256(original).hexdigest()
    candidates = [row for row in json.loads(original) if row["candidate_exposure_only"] is True]
    require(len(candidates) == 14 and len({row["id"] for row in candidates}) == 14,
            "The frozen development non-target candidates changed")
    for row in candidates:
        require(re.fullmatch(r"[A-Za-z0-9_-]+", row["id"]) and row["wav"] == row["id"] + ".wav",
                "Invalid non-target candidate filename")
        source = inputs / row["wav"]
        require(digest(source) == row["wav_sha256"], "Listening candidate bytes changed")
        with wave.open(str(source), "rb") as stream:
            require(stream.getparams()[:4] == (1, 2, 16000, row["samples"]), "Listening candidate format changed")

    out.mkdir()
    assignment = {}
    for reviewer in ("review_a", "review_b"):
        folder = out / reviewer
        folder.mkdir()
        labels = {}
        for row in candidates:
            token = sha256(f"{manifest_sha}:{reviewer}:{row['id']}".encode()).hexdigest()[:20]
            labels[token] = row
        assignment[reviewer] = labels
        options = []
        for token, row in sorted(labels.items()):
            filename = f"{token}.wav"
            shutil.copyfile(inputs / row["wav"], folder / filename)
            require(digest(folder / filename) == row["wav_sha256"], "Packet copy did not preserve the actual replay")
            options.append(dict(case_id=token, wav=filename, samples=row["samples"],
                                voice_or_lyrics="pending", excluded_intervals_samples=[], notes=""))
        write_json(folder / "listening-review.json", dict(rate=16000, observer_id="", entries=options))
        (folder / "README.md").write_text(
            "# 本地试听\n\n"
            "请独立试听这 14 份录音。voice_or_lyrics 使用 yes、no 或 uncertain。"
            "有疑似人声、歌词或无法确定的区间时，用 excluded_intervals_samples 记录半开区间，"
            "坐标为从零开始的 16 kHz 采样号。notes 可记声音类别和时间。请勿转写内容。\n\n"
            "录音来源于 DEMAND 与 FSD50K 开发集合。DEMAND 署名 Joachim Thiemann、"
            "Nobutaka Ito、Emmanuel Vincent，DOI 10.5281/zenodo.1227121，按作者随附 CC BY-SA 3.0；"
            "所选 FSD50K 条目标为 CC0-1.0，DOI 10.5281/zenodo.4060432。音频统一转为 16 kHz 单声道。\n",
            encoding="utf-8")
    write_json(out / "custodian-mapping.json", dict(scope="development candidate listening only",
                                                     input_manifest_sha256=manifest_sha,
                                                     candidates=len(candidates), assignments=assignment,
                                                     eligible_exposure_seconds=0))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.inputs, args.out)


if __name__ == "__main__":
    main()
