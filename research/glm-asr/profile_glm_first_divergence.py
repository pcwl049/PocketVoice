"""Trace first GLM-ASR BF16/HTP disagreements on frozen ASCEND fixtures."""
import argparse
import hashlib
import json
from pathlib import Path
import wave

import numpy as np
import torch
from transformers import AutoProcessor, GlmAsrForConditionalGeneration


def rank(scores, token):
    value = scores[token]
    return {"token": token, "score": float(value), "rank": int((scores > value).sum()) + 1,
            "ties": int((scores == value).sum())}


def trace(model, processor, fixture, wav, case, output):
    with wave.open(str(wav), "rb") as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, 16000):
            raise ValueError(f"Unexpected WAV format: {wav}")
        pcm = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(np.float32) / 32768
    if hashlib.sha256(wav.read_bytes()).hexdigest() != case["sha256"]:
        raise ValueError(f"Unexpected input SHA: {wav}")

    request = processor.apply_transcription_request(pcm).to(model.device, model.dtype)
    ids = request["input_ids"][0].numpy().astype("<i4", copy=False)
    mel = request["input_features"].float().numpy().astype("<f4", copy=False)
    if (ids.tobytes() != (fixture / "prompt.i32").read_bytes()
            or mel.tobytes() != (fixture / "input_features.f32").read_bytes()):
        raise ValueError(f"Processor no longer matches the frozen fixture: {wav}")

    bf16, htp = case["bf16_tokens"], case["htp_tokens"]
    first = next(i for i, (left, right) in enumerate(zip(bf16, htp)) if left != right)
    seen_hidden = []
    seen_projection = []
    head = model.get_output_embeddings()
    hooks = (
        head.register_forward_pre_hook(lambda _, args: seen_hidden.append(args[0][:, -1, :].clone())),
        model.model.multi_modal_projector.register_forward_hook(
            lambda _, inputs, value: seen_projection.append(value.detach().float().clone())),
    )
    try:
        result = model.generate(**request, do_sample=False, max_new_tokens=min(32, 128-ids.size),
                                return_dict_in_generate=True, output_scores=True)
    finally:
        for hook in hooks:
            hook.remove()

    if result.sequences[0, ids.size:].tolist() != bf16 or len(seen_hidden) != len(bf16):
        raise ValueError(f"BF16 output failed the frozen tape check: {wav}")
    projection, = seen_projection
    audio_slots = int(np.count_nonzero(ids == processor.audio_token_id))
    projection[:, :audio_slots, :].contiguous().numpy().astype("<f4").tofile(output/f"{case['id']}-projected.f32")

    bf16_scores = result.scores[first][0].float()
    bf16_alt = rank(bf16_scores, htp[first])
    fp32_scores = torch.nn.functional.linear(
        seen_hidden[first].float(), head.weight.float(), None if head.bias is None else head.bias.float())[0]
    fp32_alt = rank(fp32_scores, htp[first])
    return dict(id=case["id"], first_divergent_index=first, shared_prefix=bf16[:first],
                bf16_choice=rank(bf16_scores,bf16[first]), bf16_htp_candidate=bf16_alt,
                bf16_margin=float(bf16_scores[bf16[first]]-bf16_scores[htp[first]]),
                fp32_head_argmax=int(fp32_scores.argmax()), fp32_htp_candidate=fp32_alt,
                fp32_head_margin=float(fp32_scores[bf16[first]]-fp32_scores[htp[first]]),
                audio_projection_shape=list(projection[:, :audio_slots, :].shape),
                bf16_stop=case["bf16_stop"], htp_stop=case["htp_stop"])


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkpoint", type=Path)
    cli.add_argument("evidence", type=Path)
    cli.add_argument("output", type=Path)
    args=cli.parse_args()
    paired=json.loads((args.evidence/"paired-bf16-score.json").read_text(encoding="utf-8"))
    revision=(args.checkpoint/"REVISION.txt").read_text(encoding="utf-8").strip()
    if revision != paired["model_revision"]:
        raise ValueError(f"Unexpected checkpoint revision: {revision}")
    frozen=json.loads((args.evidence/"fixtures/manifest.json").read_text(encoding="utf-8"))
    fixtures={entry["wav"]:entry["name"] for entry in frozen}
    cases=[case for case in paired["rows"] if not case["exact_tokens"]]
    torch.set_num_threads(3)
    processor=AutoProcessor.from_pretrained(args.checkpoint,local_files_only=True)
    model=GlmAsrForConditionalGeneration.from_pretrained(
        args.checkpoint,local_files_only=True,dtype=torch.bfloat16,attn_implementation="eager").eval()
    args.output.mkdir(exist_ok=True)
    with torch.inference_mode():
        results=[trace(model,processor,args.evidence/"fixtures"/fixtures[case["wav"]],
                       args.evidence/"wav"/case["wav"],case,args.output) for case in cases]
    report=json.dumps(dict(checkpoint_revision=revision,rows=results),indent=2)
    (args.output/"summary.json").write_text(report+"\n",encoding="utf-8")
    print(report)


if __name__=="__main__":
    main()
