"""Score a released DFlash draft against a frozen BF16 greedy target tape on CPU."""
import argparse
import json
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import load_file

from model.release import load_release  # From jimburtoft/qwen3-asr-dflash on PYTHONPATH.


def draft_states(draft, embedding, features, anchor):
    pos = features.shape[1]
    block = torch.full((1, draft.cfg.block_size), draft.cfg.mask_token_id)
    block[0, 0] = anchor
    return draft(embedding[block], features, torch.arange(pos, pos+draft.cfg.block_size)[None],
                 torch.arange(pos)[None], None)


def propose(draft, embedding, features, anchor, head_rows=None):
    state = draft_states(draft, embedding, features, anchor)
    output_rows = state[:, 1:] if head_rows is None else state[:, 1:1+head_rows]
    return (output_rows @ embedding.T).argmax(-1)[0].tolist()


@torch.inference_mode()
def replay(draft_path, target_path, capture_path, verifier_width=None):
    draft = load_release(draft_path, dtype=torch.bfloat16).eval()
    cfg = draft.cfg
    tape = load_file(str(capture_path))
    truth = tape["next_tokens"][0].tolist()
    ids = tape["input_ids"]
    prompt = ids.shape[1] - len(truth) + 1
    if prompt < 1 or ids[0, prompt:].tolist() != truth[:-1] or truth[-1] not in (151643, 151645):
        raise ValueError("Misaligned target tape")
    with safe_open(target_path, framework="pt") as store:
        embedding = store.get_tensor("model.language_model.embed_tokens.weight")
    features = torch.cat([tape[f"layer_{i}"] for i in cfg.target_layer_ids], dim=-1)
    rounds = []
    anchor = 0
    while anchor + 1 < len(truth):
        pos = prompt + anchor
        candidates = propose(draft, embedding, features[:, :pos], truth[anchor])
        if verifier_width is not None:
            candidates = candidates[:verifier_width]
        expected = truth[anchor+1:anchor+1+len(candidates)]
        accepted = next((i for i, (a, b) in enumerate(zip(candidates, expected)) if a != b), len(expected))
        rounds.append(dict(anchor_index=anchor, candidates=candidates, eligible=len(expected), accepted=accepted))
        # The fixed-width Qwen verifier has no extra logit row for a bonus token.
        corrected = accepted < len(expected)
        bonus = verifier_width is None and not corrected and anchor + accepted + 1 < len(truth)
        anchor += accepted + int(corrected or bonus)
    report = dict(prompt_rows=prompt, reference_tokens=truth, rounds=rounds,
                  accepted=sum(r["accepted"] for r in rounds), eligible=sum(r["eligible"] for r in rounds))
    with safe_open(capture_path, framework="pt") as source:
        provenance = source.metadata() or {}
        if "target_tape" in provenance:
            report.update(target_tape=provenance["target_tape"], native_log=provenance["native_log"],
                          bf16_tokens_match=provenance["bf16_tokens_match"] == "true")
    if verifier_width is not None:
        report["verifier_width"] = verifier_width
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("draft", "target", "capture"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--verifier-width", type=int, choices=(2, 4, 8),
                        help="Model Qwen fixed-width verification without an extra bonus row")
    args = parser.parse_args()
    torch.set_num_threads(3)
    print(json.dumps(replay(args.draft, args.target, args.capture, args.verifier_width), indent=2))
