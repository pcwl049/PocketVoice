"""Serve the pinned development SenseVoice CPU comparator over local SSH stdio."""
import argparse
from hashlib import file_digest, sha256
from importlib.metadata import version
import json
from pathlib import Path
import struct
import sys

import numpy as np
import sherpa_onnx

from pv_next_eval import require
from pv_next_resampler_speech import EXPECTED_MODEL


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--itn-off", action="store_true", help="Development-only ITN comparison")
    args = parser.parse_args()
    digests = {}
    for name, expected in EXPECTED_MODEL.items():
        with (args.model / name).open("rb") as stream:
            digests[name] = file_digest(stream, "sha256").hexdigest()
        require(digests[name] == expected, "CPU development comparator identity changed")
    model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(args.model / "model.int8.onnx"), tokens=str(args.model / "tokens.txt"),
        provider="cpu", num_threads=2, language="auto", use_itn=not args.itn_off)
    print(json.dumps(dict(ready=True, backend="sensevoice_cpu", model_sha256=digests,
                          sherpa_onnx_version=version("sherpa-onnx"), use_itn=not args.itn_off)), flush=True)
    input_stream = sys.stdin.buffer
    while header := input_stream.read(4):
        count, = struct.unpack("<I", header)
        require(0 < count <= 128000, "Unsupported PCM frame count")
        raw = input_stream.read(count * 4)
        require(len(raw) == count * 4, "Truncated replay PCM")
        samples = np.frombuffer(raw, dtype="<f4")
        require(np.isfinite(samples).all() and np.max(np.abs(samples)) <= 1, "Invalid replay PCM")
        stream = model.create_stream()
        stream.accept_waveform(16000, samples)
        model.decode_stream(stream)
        result = stream.result
        print(json.dumps(dict(text=result.text.strip(), event=result.event or "", pcm_sha256=sha256(raw).hexdigest())),
              flush=True)


if __name__ == "__main__":
    main()
