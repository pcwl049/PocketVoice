"""Compute the BF16 DFlash context for a fixed first token and compare full-prefill captures."""
import argparse
import json
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import save_file
from transformers import AutoModelForMultimodalLM

from capture_dflash_target import LAYERS


@torch.inference_mode()
def capture_seed(checkpoint, captures, output):
    revision = (checkpoint / "REVISION.txt").read_text().strip()
    with safe_open(captures[0], framework="pt") as tape:
        token = int(tape.get_tensor("input_ids")[0, 0])
    model = AutoModelForMultimodalLM.from_pretrained(checkpoint, local_files_only=True, dtype=torch.bfloat16,
                                                    attn_implementation="eager").eval()
    ids = torch.tensor([[token]])
    result = model.model.language_model(input_ids=ids, use_cache=False, output_hidden_states=True)
    seed = {f"layer_{i}": result.hidden_states[i+1].clone() for i in LAYERS}
    comparisons = {}
    for path in captures:
        with safe_open(path, framework="pt") as tape:
            if tape.metadata()["revision"] != revision or int(tape.get_tensor("input_ids")[0, 0]) != token:
                raise ValueError("Seed token or target revision mismatch")
            differences = {}
            for key, single in seed.items():
                full = tape.get_tensor(key)[:, :1]
                if single.shape != (1, 1, 2048) or full.shape != single.shape or full.dtype != single.dtype:
                    raise ValueError(f"Incompatible seed row at {key}")
                differences[key] = dict(changed=int((single != full).sum()),
                                        max_abs=float((single.float()-full.float()).abs().max()))
            comparisons[tape.metadata()["wav"]] = differences
    save_file({"input_ids": ids, **seed}, str(output), metadata={"revision": revision})
    return dict(token=token, revision=revision, full_prefill_comparisons=comparisons)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkpoint", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("captures", nargs="+", type=Path)
    args = cli.parse_args()
    torch.set_num_threads(3)
    print(json.dumps(capture_seed(args.checkpoint, args.captures, args.output), indent=2))
