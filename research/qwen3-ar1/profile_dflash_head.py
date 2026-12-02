"""Compare the complete and verifier-width vocabulary projections on identical states."""
import argparse
import json
from pathlib import Path
from time import perf_counter

import torch
from safetensors import safe_open
from safetensors.torch import load_file

from replay_dflash_draft import draft_states, load_release


@torch.inference_mode()
def profile(draft, weight, capture, previous):
    tape = load_file(str(capture))
    width = previous["verifier_width"]
    features = torch.cat([tape[f"layer_{i}"] for i in draft.cfg.target_layer_ids], dim=-1)
    results = []
    for row in previous["rounds"]:
        anchor = row["anchor_index"]
        pos = previous["prompt_rows"] + anchor
        states = draft_states(draft, weight, features[:, :pos], previous["reference_tokens"][anchor])
        trials = []
        full_width = draft.cfg.block_size - 1
        for count in (full_width, width, full_width, width, width, full_width):
            start = perf_counter()
            predicted = (states[:, 1:count+1] @ weight.T).argmax(-1)[0, :width].tolist()
            elapsed = (perf_counter() - start) * 1000
            trials.append(dict(width=count, ms=elapsed, ids=predicted))
        full = (states[:, 1:] @ weight.T)[0, :width].float()
        short = (states[:, 1:width+1] @ weight.T)[0].float()
        top = full.topk(2, dim=-1).values
        results.append(dict(sample=capture.stem, anchor=anchor, expected=row["candidates"], trials=trials[2:],
                            differing_logits=int((full != short).sum()), max_abs_logit_delta=float((full-short).abs().max()),
                            min_full_margin=float((top[:, 0]-top[:, 1]).min())))
    return results


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("draft", type=Path)
    cli.add_argument("target", type=Path)
    cli.add_argument("--case", nargs=2, type=Path, action="append", required=True, metavar=("FEATURES", "REPLAY"))
    args = cli.parse_args()
    torch.set_num_threads(3)
    draft = load_release(args.draft, dtype=torch.bfloat16).eval()
    with safe_open(args.target, framework="pt") as store:
        weight = store.get_tensor("model.language_model.embed_tokens.weight")
    results = []
    for capture, report in args.case:
        results.extend(profile(draft, weight, capture, json.loads(report.read_text(encoding="utf-8"))))
    print(json.dumps(results, indent=2))
