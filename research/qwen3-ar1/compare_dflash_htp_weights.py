"""Compare three draft arithmetic modes at identical anchors on native HTP tapes."""
import argparse
import json
from pathlib import Path

from safetensors import safe_open
import torch

from dflash_context_cache import DraftContextCache
from quantize_dflash_weights import load_quantized, score
from replay_dflash_draft import load_release


@torch.inference_mode()
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("draft", "packed", "target", "captures"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    torch.set_num_threads(3)
    runs = sorted(args.captures.glob("*-draft.json"))
    if not runs:
        parser.error("No native HTP draft replays")
    cases = {}
    with safe_open(args.target, framework="pt") as target:
        weight = target.get_tensor("model.language_model.embed_tokens.weight")
    for mode in ("bf16", "w8_bf16", "dynamic_int8"):
        if mode == "bf16":
            draft = load_release(args.draft, dtype=torch.bfloat16).eval()
        else:
            draft = load_quantized(args.draft, args.packed, cpu_int8=mode == "dynamic_int8")
        for report in runs:
            name = report.name.removesuffix("-draft.json")
            tape = args.captures / (name + ".safetensors")
            with safe_open(tape, framework="pt") as store:
                if store.metadata().get("target_tape") != "untapped HTP AR1":
                    raise ValueError("Expected a native HTP target tape")
            result = score(draft, weight, tape, report)
            for row in result["rounds"]:
                if mode == "bf16" and row["w8"] != row["bf16"]:
                    raise ValueError("Four-row Head failed to reproduce BF16 capture proposals")
            with safe_open(tape, framework="pt") as store:
                features = torch.cat([store.get_tensor(f"layer_{i}") for i in draft.cfg.target_layer_ids], dim=-1)
                truth = store.get_tensor("next_tokens")[0].tolist()
            prompt = features.shape[1] - len(truth) + 1
            cache = DraftContextCache(draft)
            rows = []
            for r in result["rounds"]:
                i = r["anchor"]
                end = prompt + i
                cached = cache.propose(weight, features[:, cache.length:end], truth[i], end, 4)
                expected = truth[i+1:i+5]
                accepted = next((j for j, (a, b) in enumerate(zip(cached, expected)) if a != b), len(expected))
                rows.append(dict(anchor=i, candidates=r["w8"], eligible=r["eligible"], accepted=r["w8_accepted"],
                                 cached_candidates=cached, cached_accepted=accepted))
            cases.setdefault(name, {})[mode] = rows
        del draft
    print(json.dumps(dict(width=4, anchor_source="BF16 draft replay on native HTP features",
                          cpu_quantized_engine=torch.backends.quantized.engine, cases=cases), indent=2))


if __name__ == "__main__":
    main()
