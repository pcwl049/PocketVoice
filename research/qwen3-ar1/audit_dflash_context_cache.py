"""Compare incremental draft K/V against full-context projection at each frozen anchor."""
import argparse
import json
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import load_file
from model.dflash import apply_rope, rope_cos_sin

from dflash_context_cache import DraftContextCache
from replay_dflash_draft import load_release, propose


@torch.inference_mode()
def audit(draft, embedding, path, control):
    tape = load_file(str(path))
    width = control["verifier_width"]
    features = torch.cat([tape[f"layer_{i}"] for i in draft.cfg.target_layer_ids], dim=-1)
    cache = DraftContextCache(draft)
    rows = []
    for row in control["rounds"]:
        anchor = row["anchor_index"]
        token = control["reference_tokens"][anchor]
        pos = control["prompt_rows"] + anchor
        prefix = features[:, :pos]
        original_length = cache.length
        cached = cache.propose(embedding, features[:, original_length:pos], token, pos, width)
        baseline = propose(draft, embedding, prefix, token, width)
        if baseline != row["candidates"]:
            raise ValueError("Full-context draft differs from the frozen anchor")
        projected = draft.hidden_norm(draft.fc(prefix))
        rope = rope_cos_sin(torch.arange(pos)[None], draft.cfg.head_dim, draft.cfg.rope_theta, projected.dtype)
        changed, peak, elements = 0, 0., 0
        for i, layer in enumerate(draft.layers):
            a = layer.self_attn
            shape = (1, pos, a.nkv, a.hd)
            k = apply_rope(a.k_norm(a.k_proj(projected).view(shape)).transpose(1, 2), *rope)
            v = a.v_proj(projected).view(shape).transpose(1, 2)
            for observed, full in zip(cache.history[i], (k, v), strict=True):
                if observed.shape != full.shape:
                    raise ValueError("Cache shape differs from full projection")
                elements += full.numel()
                changed += int((observed != full).sum())
                peak = max(peak, float((observed.float()-full.float()).abs().max()))
        rows.append(dict(anchor=anchor, position=pos, added_rows=pos-original_length, elements=elements,
                         different_kv=changed, max_abs=peak, cached=cached, full=baseline))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("draft", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--case", nargs=2, type=Path, action="append", required=True, metavar=("FEATURES", "REPLAY"))
    args = parser.parse_args()
    torch.set_num_threads(3)
    draft = load_release(args.draft, dtype=torch.bfloat16).eval()
    with safe_open(args.target, framework="pt") as store:
        weight = store.get_tensor("model.language_model.embed_tokens.weight")
    results = {path.stem: audit(draft, weight, path, json.loads(report.read_text())) for path, report in args.case}
    print(json.dumps(results, indent=2))
