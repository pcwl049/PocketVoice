"""Score a released DFlash draft against a frozen BF16 greedy target tape on CPU."""
import argparse
import json
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import load_file

from model.release import load_release  # From jimburtoft/qwen3-asr-dflash on PYTHONPATH.


@torch.inference_mode()
def replay(draft_path, target_path, capture_path):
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
        block = torch.full((1, cfg.block_size), cfg.mask_token_id)
        block[0, 0] = truth[anchor]
        state = draft(embedding[block], features[:, :pos], torch.arange(pos, pos+cfg.block_size)[None],
                      torch.arange(pos)[None], None)
        candidates = (state[:, 1:] @ embedding.T).argmax(-1)[0].tolist()
        expected = truth[anchor+1:anchor+1+len(candidates)]
        accepted = next((i for i, (a, b) in enumerate(zip(candidates, expected)) if a != b), len(expected))
        rounds.append(dict(anchor_index=anchor, candidates=candidates, eligible=len(expected), accepted=accepted))
        # Reference supplies the first correction or the bonus token after a full block.
        anchor += accepted + 1
    return dict(prompt_rows=prompt, reference_tokens=truth, rounds=rounds,
                accepted=sum(r["accepted"] for r in rounds), eligible=sum(r["eligible"] for r in rounds))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("draft", "target", "capture"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    torch.set_num_threads(3)
    print(json.dumps(replay(args.draft, args.target, args.capture), indent=2))
