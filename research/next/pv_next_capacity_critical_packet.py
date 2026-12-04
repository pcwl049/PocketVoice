"""Prepare a targeted, blinded development listening packet from capacity A/B logs."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
import unicodedata
import wave

from pv_next_eval import require
from pv_next_native_context_parity import file_sha, observe


NUMERIC = re.compile(
    r"\b[0-9]+(?:[.,:][0-9]+)*\b|"
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|"
    r"percent|kilometers?|kilograms?|seconds?|minutes?|hours?|dollars?)\b|"
    r"[零〇一二两三四五六七八九十百千万亿]+(?:年|月|日|号|天|次|元|块|秒|分钟|小时|公里|斤|公斤|度)"
)
NEGATION = re.compile(
    r"\b(?:no|not|never|none|neither|nor|cannot|without|[a-z]+n't)\b|"
    r"不能|没有|无法|不会|并非|不是|不得|未能|不可|不必|不要|不许"
)


def flags(text):
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    result = set()
    if NUMERIC.search(normalized):
        result.add("number_or_unit_literal")
    if NEGATION.search(normalized):
        result.add("negation_literal")
    return result


def read_arm(directory, cap, source_digest):
    plan = directory / "input" / "packet.json"
    packet = json.loads(plan.read_bytes())
    require(packet["source_packet_sha256"] == source_digest and packet.get("capacity", 128000) == cap,
            "Capacity logs are outside the common source packet")
    log = directory / "automatic-vad.log"
    _, outcomes = observe(log, packet["clips"])
    ids = {row["id"] for row in packet["originals"]}
    texts = defaultdict(list)
    unlimited = defaultdict(list)
    for chunk, result in zip(packet["clips"], outcomes, strict=True):
        uid = chunk["id"]
        require(result["ok"] and uid in ids, "Unexpected or failed capacity request")
        if chunk["cap"] == cap:
            texts[uid].append(result["text"])
        else:
            require(chunk["cap"] == 0, "Unexpected capacity in the input packet")
            unlimited[uid].append((result["text"], result["emotion"], result["event"]))
    return dict(plan_sha256=file_sha(plan), log_sha256=file_sha(log),
                texts={uid: " ".join(texts[uid]).strip() for uid in ids}, unlimited=unlimited)


def write_json(path, content):
    with path.open("x", encoding="utf-8") as output:
        json.dump(content, output, indent=2, ensure_ascii=False)
        output.write("\n")


def prepare(source_path, pcm_path, eight, ten, out, custody):
    source = json.loads(source_path.read_bytes())
    require(source["sample_rate"] == 16000 and len(source["clips"]) == 228
            and file_sha(pcm_path) == source["pcm_sha256"], "Unexpected original audio packet")
    stamp = file_sha(source_path)
    arms = {cap: read_arm(path, cap, stamp) for cap, path in ((128000, eight), (160000, ten))}
    require(arms[128000]["unlimited"] == arms[160000]["unlimited"],
            "The two physical runs do not share identical unlimited outputs")
    require(not custody.resolve().is_relative_to(out.resolve()) and not custody.exists(),
            "Custody mapping must be a new file outside the listening packet")
    cases, counts, all_marks = [], Counter(), Counter()
    changed = 0
    begin = 0
    for clip in source["clips"]:
        uid = clip["id"]
        a, b = arms[128000]["texts"][uid], arms[160000]["texts"][uid]
        markers = flags(clip["reference"]) | flags(a) | flags(b)
        all_marks.update(markers)
        if a != b:
            changed += 1
            if markers:
                counts.update(markers)
                cases.append((clip, begin, a, b, sorted(markers)))
        begin = clip["end"]
    require(cases and len({row[0]["id"] for row in cases}) == len(cases), "No distinct marked cases to review")
    out.mkdir()
    mappings = {}
    for folder in ("review_a", "review_b"):
        reviewer = out / folder
        reviewer.mkdir()
        items, mapping = [], {}
        with pcm_path.open("rb") as stream:
            for clip, start, a, b, marks in cases:
                key = secrets.token_hex(10)
                split = bool(secrets.randbits(1))
                wav_name = key + ".wav"
                stream.seek(2 * start)
                frames = clip["end"] - start
                pcm = stream.read(frames * 2)
                require(len(pcm) == frames * 2 and sha256(pcm).hexdigest() == clip["pcm_sha256"],
                        "An original listening clip differs from the frozen input")
                with wave.open(str(reviewer / wav_name), "wb") as wav:
                    wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    wav.writeframes(pcm)
                item = dict(case_id=key, wav=wav_name, text_a=b if split else a, text_b=a if split else b)
                for side in ("a", "b"):
                    for check in ("numbers_units", "negation"):
                        item[f"{side}_{check}"] = "pending"
                items.append(item)
                mapping[key] = dict(source_id=clip["id"], pcm_sha256=clip["pcm_sha256"],
                                    a_capacity=160000 if split else 128000,
                                    b_capacity=128000 if split else 160000, triage_markers=marks)
        write_json(reviewer / "observations.json", dict(observer_id="", entries=sorted(items, key=lambda x: x["case_id"])))
        (reviewer / "README.md").write_text(
            "# 开发语音关键内容独立试听\n\n"
            "先听完整原音，分别判断 A 和 B 的数值、单位及肯否含义。保留语义时填 yes，漏掉、"
            "改变或新增该类内容时填 no。听不清填 uncertain。原音和回答均无该类内容时填 not_present。"
            "两位评审各自填一份，首次填写前不要对答案。文字格式差异可以保留。材料为定向筛查，"
            "请勿把样本数解释成全部讲话的机会数。\n", encoding="utf-8")
        mappings[folder] = mapping
    audit = dict(scope="targeted development listening preparation; no semantic verdict or G04 decision",
                 source_packet_sha256=stamp, paired_utterances=len(source["clips"]), changed_transcripts=changed,
                 case_count=len(cases), all_literal_marks=all_marks, selected_literal_marks=counts,
                 cases_by_language=Counter(clip["language"] for clip, *_ in cases),
                 arm_log_sha256={str(cap): data["log_sha256"] for cap, data in arms.items()},
                 reviews_completed=0)
    write_json(custody, dict(audit=audit, reviewer_assignments=mappings))
    write_json(out / "packet-audit.json", audit)
    print(json.dumps(audit, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("source", "pcm", "eight", "ten", "out", "custody"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    prepare(args.source, args.pcm, args.eight, args.ten, args.out, args.custody)
