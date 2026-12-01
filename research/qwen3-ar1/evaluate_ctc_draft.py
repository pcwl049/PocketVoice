"""Measure strict SenseVoice draft token overlap with frozen Qwen AR1 speech tokens."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics
import time
import wave

ASR_TEXT = 151704
EOS = frozenset((151643, 151645))


def read_targets(file):
    rows = {}
    with file.open(encoding="utf-8") as source:
        for line in source:
            utt = json.loads(line)
            for part in utt["segments"]:
                name = part["wav"]
                if name in rows or Path(name).name != name:
                    raise ValueError(f"Unexpected or duplicate segment name {name}")
                tokens = part["tokens"]
                try:
                    start = tokens.index(ASR_TEXT) + 1
                except ValueError:
                    start = None
                rows[name] = {
                    "language": utt["language"],
                    "tokens": tokens[start:] if start is not None else None,
                }
    return rows


def prefix_length(proposal, target):
    length = 0
    for candidate, expected in zip(proposal, target):
        if candidate != expected or expected in EOS:
            break
        length += 1
    return length


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ctc-model", "ctc-tokens", "tokenizer", "wav-dir", "target", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()

    import numpy as np
    import sherpa_onnx
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer, local_files_only=True)
    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(args.ctc_model), tokens=str(args.ctc_tokens),
        num_threads=2, language="auto", use_itn=False
    )
    targets = read_targets(args.target)
    rows = defaultdict(list)
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / "segments.jsonl").open("x", encoding="utf-8") as stream:
        for index, (name, reference) in enumerate(list(targets.items())[:args.limit], 1):
            with wave.open(str(args.wav_dir / name), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
                    raise ValueError(f"Wrong PCM format for {name}")
                pcm = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32) / 32768

            begin = time.perf_counter_ns()
            state = recognizer.create_stream()
            state.accept_waveform(16000, pcm)
            recognizer.decode_stream(state)
            recognized = time.perf_counter_ns()
            text = state.result.text.strip()
            draft = tokenizer.encode(text, add_special_tokens=False)
            tokenized = time.perf_counter_ns()
            target = reference["tokens"]
            entry = dict(name=name, language=reference["language"], duration_s=pcm.size/16000,
                         draft_text=text, proposed=draft, target=target,
                         accepted=prefix_length(draft,target) if target is not None else None,
                         ctc_ms=(recognized-begin)/1e6, tokenize_ms=(tokenized-recognized)/1e6)
            rows["all"].append(entry)
            rows[entry["language"]].append(entry)
            stream.write(json.dumps(entry,ensure_ascii=False)+"\n")
            if index % 100 == 0:
                stream.flush()
                print(index, "segments", flush=True)

    summary = {}
    for language, group in rows.items():
        comparable = [r for r in group if r["accepted"] is not None]
        costs = [r["ctc_ms"]+r["tokenize_ms"] for r in group]
        offered = sum(len(r["proposed"]) for r in comparable)
        matched = sum(r["accepted"] for r in comparable)
        summary[language] = dict(segments=len(group), comparable=len(comparable), offered=offered, matched=matched,
                                accepted_fraction=matched/offered if offered else None,
                                all_rejected=sum(r["accepted"]==0 for r in comparable),
                                mean_matched=matched/len(comparable) if comparable else None,
                                ctc_and_tokenizer_p50_ms=statistics.median(costs),
                                ctc_and_tokenizer_p95_ms=statistics.quantiles(costs,n=100,method="inclusive")[94]
                                if len(costs)>1 else costs[0])
    (args.output / "summary.json").write_text(json.dumps(summary,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(summary,indent=2))


if __name__ == "__main__":
    main()
