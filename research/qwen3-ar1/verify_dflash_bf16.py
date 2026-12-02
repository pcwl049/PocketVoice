"""Generate with real BF16 DFlash proposals, batched target verification and KV rollback."""
import argparse
import json
from pathlib import Path
from time import perf_counter
import wave

import numpy as np
import torch
from transformers import AutoModelForMultimodalLM, AutoProcessor

from replay_dflash_draft import load_release, propose
from dflash_context_cache import DraftContextCache


@torch.inference_mode()
def generate_draft(target, draft, request, width, narrow_head=False, cache_context=False, limit=64):
    eos = target.generation_config.eos_token_id
    prompt = request["input_ids"].shape[1]
    states = {}
    def observe(i):
        def hook(_layer, _inputs, hidden):
            states[i] = hidden
        return hook
    hooks = [target.model.language_model.layers[i].register_forward_hook(observe(i))
             for i in draft.cfg.target_layer_ids]
    try:
        first = target(**request, logits_to_keep=1, use_cache=True)
        cache = first.past_key_values
        published = [int(first.logits[0, -1].argmax())]
        context = torch.cat([states[i] for i in draft.cfg.target_layer_ids], dim=-1)
        draft_cache = DraftContextCache(draft) if cache_context else None
        rounds = []
        while published[-1] not in eos and len(published) < limit:
            pos = prompt + len(published) - 1
            if cache.get_seq_length() != pos or context.shape[1] + (draft_cache.length if draft_cache else 0) != pos:
                raise ValueError("Target KV and DFlash context disagree with the publication cursor")
            needed = min(width, limit-len(published))
            embedding = target.get_input_embeddings().weight
            if draft_cache:
                head_rows = needed if narrow_head else draft.cfg.block_size - 1
                proposed = draft_cache.propose(embedding, context, published[-1], pos, head_rows)[:needed]
            else:
                proposed = propose(draft, embedding, context, published[-1], needed if narrow_head else None)[:needed]
            block = torch.tensor([[published[-1], *proposed[:-1]]])
            batch = target(input_ids=block, use_cache=True, past_key_values=cache)
            cache = batch.past_key_values
            decisions = batch.logits.argmax(-1)[0].tolist()
            accepted = 0
            start = len(published)
            for candidate, actual in zip(proposed, decisions, strict=True):
                published.append(actual)
                accepted += int(candidate == actual)
                if candidate != actual or actual in eos:
                    break
            used = len(published) - start
            discarded = len(proposed) - used
            if discarded:
                cache.crop(-discarded)
            if cache.get_seq_length() != pos + used:
                raise ValueError("Incorrect retained KV length after verification")
            rows = torch.cat([states[i][:, :used] for i in draft.cfg.target_layer_ids], dim=-1)
            context = rows if draft_cache else torch.cat((context, rows), dim=1)
            rounds.append(dict(anchor_index=start-1, proposed=proposed, target=decisions,
                               accepted=accepted, published=used, discarded_kv_rows=len(proposed)-used))
        return dict(width=width, prompt_rows=prompt, generated=published,
                    stop="eos" if published[-1] in eos else "limit", rounds=rounds)
    finally:
        for hook in hooks:
            hook.remove()


@torch.inference_mode()
def verify(target, draft, request, width, paired=False, narrow_head=False, cache_context=False, pair_caches=False,
           limit=64):
    prompt = request["input_ids"].shape[1]
    def greedy():
        return target.generate(**request, do_sample=False, max_new_tokens=limit)[0, prompt:].tolist()

    reference = greedy()
    result = generate_draft(target, draft, request, width, narrow_head, cache_context, limit)
    published = result["generated"]
    diff = next((i for i, (a, b) in enumerate(zip(reference, published)) if a != b), None)
    if diff is None and len(reference) != len(published):
        diff = min(len(reference), len(published))
    result.update(reference=reference, first_difference=diff)
    if paired or pair_caches:
        control = "uncached" if pair_caches else "greedy"
        if pair_caches:
            generate_draft(target, draft, request, width, narrow_head, limit=limit)
        # Both arms are warm on this recording. Each measured call starts a fresh cache.
        trials = []
        for arm in (control, "dflash", "dflash", control):
            start = perf_counter()
            if arm == "greedy":
                tokens = greedy()
            else:
                tokens = generate_draft(target, draft, request, width, narrow_head,
                                        cache_context and arm != "uncached", limit)["generated"]
            elapsed = (perf_counter() - start) * 1000
            trials.append(dict(arm=arm, elapsed_ms=elapsed, exact=tokens == reference))
        result["paired_trials"] = trials
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkpoint", type=Path)
    cli.add_argument("draft", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("wavs", nargs="+", type=Path)
    cli.add_argument("--width", type=int, choices=(1, 2, 4, 8), default=4)
    cli.add_argument("--max-new", type=int, default=64, help="Generation budget including the target's first token")
    timings = cli.add_mutually_exclusive_group()
    timings.add_argument("--paired", action="store_true", help="Time two warm, order-reversed greedy/DFlash pairs")
    timings.add_argument("--pair-caches", action="store_true", help="Time order-reversed uncached/cached DFlash pairs")
    cli.add_argument("--narrow-head", action="store_true", help="Project only the needed rows to vocabulary logits")
    cli.add_argument("--cache-context", action="store_true", help="Reuse draft context projections after target verification")
    cli.add_argument("--w8-weights", type=Path, help="Replay a packed W8 draft with BF16 arithmetic")
    cli.add_argument("--cpu-int8", action="store_true", help="Use dynamic INT8 linear kernels for the W8 draft")
    args = cli.parse_args()
    if args.cpu_int8 and not args.w8_weights:
        cli.error("--cpu-int8 requires --w8-weights")
    if args.max_new < 1:
        cli.error("--max-new must be positive")
    if args.pair_caches and not args.cache_context:
        cli.error("--pair-caches requires --cache-context")
    torch.set_num_threads(3)
    target = AutoModelForMultimodalLM.from_pretrained(args.checkpoint, local_files_only=True,
                 dtype=torch.bfloat16, attn_implementation="eager").eval()
    processor = AutoProcessor.from_pretrained(args.checkpoint, local_files_only=True)
    if args.w8_weights:
        from quantize_dflash_weights import load_quantized
        draft = load_quantized(args.draft, args.w8_weights, args.cpu_int8)
    else:
        draft = load_release(args.draft, dtype=torch.bfloat16).eval()
    args.output.mkdir(parents=True, exist_ok=True)
    for wav in args.wavs:
        with wave.open(str(wav)) as stream:
            if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (16000, 1, 2):
                raise ValueError("Expected mono 16 kHz PCM16")
            samples = np.frombuffer(stream.readframes(stream.getnframes()), "<i2").astype(np.float32)/32768
        request = processor.apply_transcription_request(samples).to(target.device, target.dtype)
        result = verify(target, draft, request, args.width, args.paired, args.narrow_head, args.cache_context,
                        args.pair_caches, args.max_new)
        if args.w8_weights:
            result["draft_weights"] = ("W8 per output channel, dynamic INT8 linear" if args.cpu_int8
                                       else "W8 per output channel, BF16 replay")
            if args.cpu_int8:
                result["quantized_engine"] = torch.backends.quantized.engine
        result["max_new"] = args.max_new
        if args.cache_context:
            result["cache_context"] = True
        if args.narrow_head:
            result["narrow_head"] = True
        (args.output / f"{wav.stem}-ar{args.width}.json").write_text(json.dumps(result, indent=2)+"\n")
        print(wav.name, "first_difference", result["first_difference"], "rounds", len(result["rounds"]), flush=True)
