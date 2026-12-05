"""Bind sent PCM to source windows, then isolate ITN on the very same decoded bytes."""
import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import wave

import numpy as np
import sherpa_onnx

from pv_next_audio_outcomes import AUDIO, delivery_issues, summarize
from pv_next_eval import require


def read_json(path):
    return json.loads(path.read_bytes())


def source_windows(root):
    demand = read_json(root / "debian-firered-demand.json")
    prior = {item["scene"]: [(window["start_sample"], window["start_sample"] + window["samples"])
                              for window in item["segments"]]
             for item in [dict(demand["positive_control"], scene="spoken-control"), *demand["sources"]]}
    fsd = read_json(root / "fsd50k-dev-negative-pilot/deb-firered-sensevoice.json")
    prior.update({item["freesound_id"]: item["baseline"]["windows"] for item in fsd["rows"]})
    return prior


def matched_pcm(run, inputs, windows):
    cases, spans = [], {}
    for receipt in read_json(run / "report.json")["cases"]:
        uid, case = receipt["id"], run / receipt["id"]
        console = (case / "console.log").read_text(encoding="utf-8-sig")
        outcome = summarize(console, allow_empty_audio=receipt["candidate_exposure_only"])
        sent = {int(segment): event for event, segment, _, _, _ in AUDIO.findall(console)
                if event in {"text", "no_text"}}
        terminals = read_json(case / "worker-terminals.json")
        require(outcome["input_samples"] == receipt["samples"]
                and outcome["audio_segments"] == len(terminals) == len(sent)
                and sent == {item["segment"]: item["terminal"] for item in terminals}
                and not delivery_issues(console, outcome), "PC replay differs from the retained ASR receipts")
        path = inputs / receipt["wav"]
        with path.open("rb") as source:
            require(file_digest(source, "sha256").hexdigest() == receipt["wav_sha256"], "Replay input changed")
            source.seek(0)
            with wave.open(source, "rb") as wav:
                samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        candidates = {}
        for start, end in windows[uid]:
            lo, hi = max(0, start - 5600), min(len(samples), end + 5600)
            raw = (samples[lo:hi].astype("<f4") / 32768).tobytes()
            candidates[sha256(raw).hexdigest()] = (lo, hi, raw)
        spans[uid] = []
        for terminal in terminals:
            require(terminal["pcm_sha256"] in candidates, "No historical source window matches the actual PCM")
            lo, hi, raw = candidates[terminal["pcm_sha256"]]
            require(hi - lo == terminal["samples"], "Source span length differs from sent PCM")
            spans[uid].append(dict(segment=terminal["segment"], start_sample=lo, end_sample=hi,
                                   pcm_sha256=terminal["pcm_sha256"]))
            cases.append((uid, raw, terminal))
    return cases, spans


def compare_itn(cases, model_dir, worker):
    for leaf, expected in worker["model_sha256"].items():
        with (model_dir / leaf).open("rb") as stream:
            require(file_digest(stream, "sha256").hexdigest() == expected, "CPU model changed before ablation")
    counts, details = {}, {}
    for label, itn in (("on", True), ("off", False)):
        model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model_dir / "model.int8.onnx"), tokens=str(model_dir / "tokens.txt"), provider="cpu",
            num_threads=2, language="auto", use_itn=itn)
        counts[label] = dict(positive=0, river=0, FSD50K=0)
        details[label] = []
        for uid, pcm, terminal in cases:
            stream = model.create_stream()
            stream.accept_waveform(16000, np.frombuffer(pcm, dtype="<f4"))
            model.decode_stream(stream)
            result = stream.result
            text = result.text.strip().encode("utf-8")
            text_sha = sha256(text).hexdigest()
            if itn:
                require(len(text) == terminal["text_bytes"] and (result.event or "") == terminal["event"],
                        "ITN-on control differs from actual relay result shape")
                require(terminal.get("raw_text_sha256", text_sha) == text_sha,
                        "ITN-on text differs from actual relay")
            group = "positive" if uid == "spoken-control" else "river" if uid == "NRIVER" else "FSD50K"
            counts[label][group] += bool(text)
            details[label].append(dict(id=uid, segment=terminal["segment"], text_bytes=len(text),
                                       text_sha256=text_sha))
        del model
    return counts, details


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "inputs", "model", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2] / "build/next/R01"
    cases, spans = matched_pcm(args.run, args.inputs, source_windows(root))
    worker = read_json(args.run / "worker.json")
    counts, details = compare_itn(cases, args.model, worker)
    result = dict(scope="actual PC-produced PCM and raw CPU results on the same windows", cases=len(cases),
                  model_sha256=worker["model_sha256"], itn_on_matches_observed_shape=True,
                  relay_text_hashes_verified=sum("raw_text_sha256" in terminal for _, _, terminal in cases), counts=counts,
                  source_spans=spans, results=details)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps(counts, indent=2))


if __name__ == "__main__":
    main()
