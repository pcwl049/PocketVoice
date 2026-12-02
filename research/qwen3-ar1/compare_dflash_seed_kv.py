"""Compare single-token target KV to the frozen Qwen 1.7B/256 HTP reset assets."""
import argparse
import json
from pathlib import Path

import numpy as np
import torch
from safetensors import safe_open
from transformers import AutoModelForMultimodalLM


@torch.inference_mode()
def compare(checkpoint, bundle, seed, dtype):
    with safe_open(seed, framework="pt") as saved:
        if saved.metadata()["revision"] != (checkpoint / "REVISION.txt").read_text().strip():
            raise ValueError("Target revision differs from feature seed")
        ids = saved.get_tensor("input_ids")
    if ids.shape != (1, 1):
        raise ValueError("Expected a single starting token")
    model = AutoModelForMultimodalLM.from_pretrained(checkpoint, local_files_only=True, dtype=dtype,
                                                    attn_implementation="eager").eval()
    cache = model.model.language_model(input_ids=ids, use_cache=True).past_key_values
    totals = dict(values=0, float_mismatches=0, max_abs=0., different_codes={"layer0_ar1": 0, "decoder_ar64": 0})
    for block in range(7):
        root = bundle / f"block-{block}"
        graphs = [g["info"] for g in json.loads((root / "metadata.json").read_text())["info"]["graphs"]]
        if {g["graphName"] for g in graphs} != set(totals["different_codes"]):
            raise ValueError("Unexpected bundle graph names")
        for local in range(4):
            layer = cache.layers[4*block + local]
            for name, tensor in (("key", layer.keys), ("value", layer.values)):
                suffix = f"{name}_{local}"
                archived = np.fromfile(root / f"new_{suffix}.raw", dtype="<f4").reshape(1024)
                single = tensor.float().numpy().reshape(1024)
                totals["values"] += single.size
                totals["float_mismatches"] += int((single != archived).sum())
                totals["max_abs"] = max(totals["max_abs"], float(np.abs(single-archived).max()))
                for graph in graphs:
                    port, = [p["info"] for p in graph["graphInputs"] if p["info"]["name"] == f"past_{suffix}"]
                    enc = port["quantizeParams"]["scaleOffset"]
                    def codes(values):
                        return np.clip(np.rint(values / np.float32(enc["scale"])) - enc["offset"], 0, 65535)
                    totals["different_codes"][graph["graphName"]] += int((codes(single) != codes(archived)).sum())
    return totals


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("checkpoint", "bundle", "seed"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--dtype", choices=("bf16", "fp32"), required=True)
    args = cli.parse_args()
    torch.set_num_threads(3)
    print(json.dumps(compare(args.checkpoint, args.bundle, args.seed,
                             torch.bfloat16 if args.dtype == "bf16" else torch.float32), indent=2))
