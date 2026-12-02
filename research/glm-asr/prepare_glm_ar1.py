"""Prepare GLM AR1 mobile inputs and an optional official BF16 reference."""
import argparse
import json
from pathlib import Path
import time
import wave

from compare_glm_tokens import basename


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bundle", type=Path, help="export static embedding, norm and RoPE tensors to this path")
    parser.add_argument("--bf16", action="store_true", help="also generate official BF16 token tapes")
    parser.add_argument("--max-new-tokens", type=int, default=32)
    parser.add_argument("--slots", type=int, default=128, help="context budget for reference and RoPE export")
    parser.add_argument("--frozen-fixtures", type=Path, help="use the saved prompt and Mel from an existing fixture set")
    parser.add_argument("wav", nargs="+", type=Path)
    args = parser.parse_args()
    if args.max_new_tokens < 1 or args.slots < 1:
        parser.error("max-new-tokens and slots must be positive")

    import numpy as np
    import torch
    from transformers import AutoProcessor, GlmAsrForConditionalGeneration

    torch.set_num_threads(4)
    processor = AutoProcessor.from_pretrained(args.checkpoint, local_files_only=True)
    model = None
    if args.bundle or args.bf16:
        model = GlmAsrForConditionalGeneration.from_pretrained(
            args.checkpoint, local_files_only=True, dtype=torch.bfloat16, attn_implementation="eager"
        ).eval()

    slots = args.slots
    audio_token = processor.audio_token_id
    frozen = {}
    if args.frozen_fixtures:
        stored = json.loads((args.frozen_fixtures / "manifest.json").read_text(encoding="utf-8"))
        frozen = {basename(row["wav"]): row for row in stored}
        if len(frozen) != len(stored):
            raise ValueError("Repeated WAV in frozen fixture manifest")
    if args.bundle:
        args.bundle.mkdir(parents=True, exist_ok=True)
        language = model.model.language_model
        with torch.no_grad():
            language.get_input_embeddings().weight.detach().half().numpy().astype("<f2", copy=False).tofile(
                args.bundle / "embedding.fp16"
            )
            language.norm.weight.detach().float().numpy().astype("<f4", copy=False).tofile(args.bundle / "norm.f32")
            shape = (1, slots, model.config.text_config.hidden_size)
            cos, sin = language.rotary_emb(torch.zeros(shape), torch.arange(slots)[None, :])
            torch.cat((cos, sin), dim=-1).numpy().astype("<f4", copy=False).tofile(args.bundle / "rope.f32")

    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, path in enumerate(args.wav):
        with wave.open(str(path), "rb") as file:
            if (file.getnchannels(), file.getsampwidth(), file.getframerate()) != (1, 2, 16000):
                raise ValueError(f"Expected 16 kHz mono PCM16: {path}")
            pcm = np.frombuffer(file.readframes(file.getnframes()), dtype="<i2").astype(np.float32) / 32768
        if pcm.size == 0:
            raise ValueError(f"Empty WAV: {path}")
        request = processor.apply_transcription_request(pcm)
        ids = request["input_ids"][0].numpy().astype("<i4", copy=False)
        mel = request["input_features"].to(torch.bfloat16).float().numpy().astype("<f4", copy=False)
        mel_frames = int(request["input_features_mask"].sum())
        audio_slots = int(np.count_nonzero(ids == audio_token))
        if mel.shape != (1, 128, 3000) or audio_slots != ((mel_frames + 1) // 2) // 4:
            raise ValueError(f"Audio feature or placeholder mismatch: {path}")
        if ids.size >= slots:
            raise ValueError(f"Prompt requires {ids.size} of {slots} context slots: {path}")
        if args.frozen_fixtures:
            archived = frozen[path.name]
            folder = args.frozen_fixtures / archived["name"]
            if (ids.tobytes() != (folder / "prompt.i32").read_bytes()
                    or archived["tokens"] != ids.size or archived["audio_tokens"] != audio_slots):
                raise ValueError(f"Frozen prompt differs from the WAV: {path}")
            mel = np.fromfile(folder / "input_features.f32", dtype="<f4").reshape(1, 128, 3000)
            if not np.isfinite(mel).all():
                raise ValueError(f"Non-finite frozen Mel: {path}")
            request["input_features"] = torch.from_numpy(mel)

        fixture = args.output / f"{index:02d}"
        fixture.mkdir(exist_ok=True)
        ids.tofile(fixture / "prompt.i32")
        mel.tofile(fixture / "input_features.f32")
        evidence = dict(name=fixture.name, wav=path.name, tokens=int(ids.size), audio_tokens=audio_slots)
        if args.bf16:
            budget = min(args.max_new_tokens, slots - ids.size)
            start = time.perf_counter()
            with torch.no_grad():
                sequence = model.generate(**request.to(model.device, model.dtype),
                                          do_sample=False, max_new_tokens=budget)
            generated = sequence[0, ids.size:].tolist()
            eos = model.config.text_config.eos_token_id
            stop = "eos" if generated and generated[-1] in eos else (
                "capacity" if budget < args.max_new_tokens else "limit"
            )
            evidence["bf16"] = dict(tokens=generated, stop=stop,
                                    transcription=processor.decode(generated, skip_special_tokens=True),
                                    elapsed_ms=round(1000 * (time.perf_counter() - start), 3))
        rows.append(evidence)
    (args.output / "manifest.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
