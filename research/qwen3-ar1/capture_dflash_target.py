"""Capture the five post-layer BF16 target features used by the 1.7B DFlash draft."""
import argparse
import json
from pathlib import Path
import wave

import numpy as np
import torch
from safetensors.torch import save_file
from transformers import AutoModelForMultimodalLM, AutoProcessor


LAYERS = (1, 7, 13, 19, 25)


def capture(checkpoint, wav, output):
    revision = (checkpoint / "REVISION.txt").read_text().strip()
    if revision != "bcd2b5b7f32b480ab5790554cfa8347f246a14f3":
        raise ValueError("Unexpected target revision")
    with wave.open(str(wav), "rb") as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, 16000):
            raise ValueError("Expected mono 16 kHz PCM16")
        audio = np.frombuffer(stream.readframes(stream.getnframes()), "<i2").astype(np.float32) / 32768
    model, info = AutoModelForMultimodalLM.from_pretrained(
        checkpoint, local_files_only=True, dtype=torch.bfloat16, attn_implementation="eager", output_loading_info=True)
    if any(info[k] for k in ("missing_keys", "unexpected_keys", "mismatched_keys")):
        raise ValueError(f"Incomplete target load: {info}")
    model.eval()
    processor = AutoProcessor.from_pretrained(checkpoint, local_files_only=True)
    request = processor.apply_transcription_request(audio).to(model.device, model.dtype)
    prompt = request["input_ids"].shape[1]
    steps = {i: [] for i in LAYERS}

    def observe(index):
        def hook(_layer, _inputs, hidden):
            steps[index].append(hidden.detach().clone())
        return hook

    with torch.inference_mode():
        args = dict(max_new_tokens=64, do_sample=False, use_cache=True)
        baseline = model.generate(**request, **args)
        hooks = [model.model.language_model.layers[i].register_forward_hook(observe(i)) for i in LAYERS]
        try:
            observed = model.generate(**request, **args)
        finally:
            for h in hooks:
                h.remove()
    tokens = observed[0, prompt:].tolist()
    if not torch.equal(observed, baseline) or not tokens or tokens[-1] not in model.generation_config.eos_token_id:
        raise ValueError("Observed greedy generation failed reference or EOS check")
    tensors = {"input_ids": observed[:, :-1].contiguous(), "next_tokens": observed[:, prompt:].contiguous().clone()}
    for i, outputs in steps.items():
        expected = [(1, prompt, 2048)] + [(1, 1, 2048)] * (len(tokens) - 1)
        if ([tuple(h.shape) for h in outputs] != expected
                or any(h.dtype != torch.bfloat16 or not torch.isfinite(h).all() for h in outputs)):
            raise ValueError(f"Invalid feature rows at layer {i}")
        tensors[f"layer_{i}"] = torch.cat(outputs, dim=1)
    save_file(tensors, str(output), metadata={"revision": revision, "wav": wav.name})
    return dict(wav=wav.name, revision=revision, prompt_rows=prompt, generated=tokens, stop="eos",
                layer_indices=list(LAYERS), feature_shape=list(tensors["layer_1"].shape))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("checkpoint", "wav", "output"):
        parser.add_argument(name, type=Path)
    options = parser.parse_args()
    torch.set_num_threads(3)
    print(json.dumps(capture(options.checkpoint, options.wav, options.output), indent=2))
