"""Run the Android fallback model configuration against fixed WAVs on a CPU host."""
import argparse
import hashlib
import json
from pathlib import Path
from time import perf_counter
import wave

import numpy as np
import sherpa_onnx


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def replay(model, wavs):
    files = ("conv_frontend.onnx", "encoder.int8.onnx", "decoder.int8.onnx",
             "tokenizer/vocab.json", "tokenizer/merges.txt", "tokenizer/tokenizer_config.json")
    report = dict(sherpa_onnx=sherpa_onnx.__version__, model_sha256={name: digest(model / name) for name in files})
    start = perf_counter()
    recognizer = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
        conv_frontend=str(model / files[0]), encoder=str(model / files[1]), decoder=str(model / files[2]),
        tokenizer=str(model / "tokenizer"), num_threads=2, sample_rate=16000, feature_dim=128,
        decoding_method="greedy_search", provider="cpu", max_total_len=512, max_new_tokens=128,
        temperature=0.000001, top_p=0.8, seed=42, hotwords="")
    report.update(cpu_threads=2, init_ms=(perf_counter()-start)*1000, requests=[])
    for path in wavs:
        with wave.open(str(path), "rb") as audio:
            if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (16000, 1, 2):
                raise ValueError(f"Expected 16 kHz mono PCM16 in {path.name}")
            frames = audio.getnframes()
            pcm = audio.readframes(frames)
        if not frames or len(pcm) != frames * 2:
            raise ValueError(f"Missing PCM frames in {path.name}")
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        stream = recognizer.create_stream()
        start = perf_counter()
        stream.accept_waveform(16000, samples)
        recognizer.decode_stream(stream)
        elapsed = (perf_counter()-start)*1000
        if not stream.result.text.strip():
            raise ValueError(f"CPU decoder returned empty text for {path.name}")
        report["requests"].append(dict(wav=path.name, wav_sha256=digest(path), frames=frames,
                                      text=stream.result.text, decode_ms=elapsed))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("wavs", nargs="+", type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(args.model, args.wavs), ensure_ascii=False, indent=2))
