"""Compare actual ITN replay arms where Windows sent the same PCM to both workers."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from pv_next_audio_outcomes import AUDIO, OSC, delivery_issues, summarize
from pv_next_eval import require
from pv_next_osc_audio_replay import PC_SHA
from pv_next_resampler_speech import EXPECTED_MODEL


EMPTY_TEXT_SHA = sha256(b"").hexdigest()


def is_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def configuration(path):
    config = read(path)
    # The two observers bind fresh loopback ports for each Windows process.
    del config["network"]["port"]
    del config["osc"]["send"]["port"]
    require(config["network"]["host"] == config["osc"]["send"]["ip"] == "127.0.0.1",
            "Pair is not a loopback replay")
    return config


def compare(on_path, off_path):
    on, off = (read(path / "report.json") for path in (on_path, off_path))
    require(all(len(arm["cases"]) == 15 and len({case["id"] for case in arm["cases"]}) == 15
                and [case["id"] for case in arm["cases"] if not case["candidate_exposure_only"]] == ["spoken-control"]
                for arm in (on, off)),
            "Pair is missing a case or the speech positive control")
    first, second = on["worker"], off["worker"]
    require(on["pc_sha256"] == off["pc_sha256"] == PC_SHA
            and first["backend"] == second["backend"] == "sensevoice_cpu"
            and first["model_sha256"] == second["model_sha256"] == EXPECTED_MODEL
            and first["sherpa_onnx_version"] == second["sherpa_onnx_version"]
            and first["use_itn"] is True and second["use_itn"] is False,
            "PC, CPU worker or recorded ITN modes do not match the paired design")
    selectors = ("id", "category", "samples", "wav_sha256", "original_sha256", "candidate_exposure_only",
                 "covered_samples")
    cases, matched = [], Counter()
    for a, b in zip(on["cases"], off["cases"], strict=True):
        require(all(a[key] == b[key] for key in selectors) and a["exit_code"] == b["exit_code"] == 0,
                "ITN arms differ in input identity, coverage or replay status")
        uid = a["id"]
        require(re.fullmatch(r"[a-zA-Z0-9_-]+", uid) is not None, "Invalid replay case ID")
        require(configuration(on_path / uid / "config.json") == configuration(off_path / uid / "config.json"),
                "Windows replay settings changed between ITN arms")
        observed = []
        for path, case in ((on_path, a), (off_path, b)):
            segments = read(path / uid / "worker-terminals.json")
            packets = read(path / uid / "osc-datagrams.json")
            require(all(type(item["segment"]) is int and item["segment"] > 0
                        and type(item["samples"]) is int and 0 < item["samples"] <= 128000
                        and is_sha(item["pcm_sha256"]) and is_sha(item["raw_text_sha256"])
                        and type(item["text_bytes"]) is int
                        and ((item["terminal"] == "text" and item["text_bytes"] > 0
                              and item["raw_text_sha256"] != EMPTY_TEXT_SHA)
                             or (item["terminal"] == "no_text" and item["text_bytes"] == 0
                                 and item["raw_text_sha256"] == EMPTY_TEXT_SHA)) for item in segments)
                    and all(packet["kind"] in {"text", "clear"} and is_sha(packet["sha256"])
                            and type(packet["bytes"]) is int and packet["bytes"] > 0 for packet in packets),
                    "Malformed terminal or OSC receipt")
            require(len(segments) == case["worker_segments"] and len({item["segment"] for item in segments}) == len(segments)
                    and sum(item["terminal"] == "text" for item in segments) == case["worker_text"]
                    and sum(packet["kind"] == "text" for packet in packets) == case["text_datagrams"],
                    "Raw terminal or OSC receipt differs from the retained summary")
            console = (path / uid / "console.log").read_text(encoding="utf-8-sig")
            outcome = summarize(console, allow_empty_audio=case["candidate_exposure_only"])
            events = AUDIO.findall(console)
            terminals = {int(seg): event for event, seg, _, _, _ in events if event in {"text", "no_text"}}
            sent = {int(seg): int(samples) for event, seg, _, samples, _ in events if event == "sent"}
            osc_segments = {int(seg) for event, seg, _ in OSC.findall(console) if event == "osc_sent"}
            require(outcome["input_samples"] == case["samples"] and outcome["audio_segments"] == len(segments)
                    and not outcome["ambiguous_osc_wait_segments"]
                    and not delivery_issues(console, outcome, Counter(packet["kind"] for packet in packets))
                    and terminals == {item["segment"]: item["terminal"] for item in segments}
                    and sent == {item["segment"]: item["samples"] for item in segments}
                    and all(terminals.get(seg) == "text" for seg in osc_segments),
                    "PC trace does not reconcile with worker terminals and OSC")
            observed.append([(item["segment"], item["samples"], item["pcm_sha256"]) for item in segments])
        same = observed[0] == observed[1]
        if not a["candidate_exposure_only"]:
            require(same and a["worker_text"] > 0 and b["worker_text"] > 0
                    and a["text_datagrams"] > 0 and b["text_datagrams"] > 0,
                    "Both arms require a completed speech positive control")
        elif same:
            matched.update(cases=1, segments=a["worker_segments"],
                           on_text=a["worker_text"], off_text=b["worker_text"],
                           on_osc=a["text_datagrams"], off_osc=b["text_datagrams"])
        cases.append(dict(id=uid, category=a["category"], same_pcm=same,
                          segments=[a["worker_segments"], b["worker_segments"]],
                          worker_text=[a["worker_text"], b["worker_text"]],
                          osc_text=[a["text_datagrams"], b["text_datagrams"]]))
    require(matched["segments"] > 0, "No matched environment PCM requests")
    return dict(scope="ITN-off engineering comparison with actual PC and loopback OSC",
                pc_sha256=PC_SHA, model_sha256=first["model_sha256"], matched_non_target=matched,
                environment_pairing="complete" if matched["cases"] == 14 else "partial",
                matched_zero_request_cases=[row["id"] for row in cases if row["same_pcm"] and row["segments"] == [0, 0]],
                cases=cases, qualifies_g04=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("on", "off", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.on, args.off)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps(result["matched_non_target"], indent=2))


if __name__ == "__main__":
    main()
