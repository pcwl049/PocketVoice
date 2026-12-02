"""Compare dynamic INT8 linears on the same activations from a frozen W8/BF16 draft."""
import argparse
import json
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import load_file

from quantize_dflash_weights import CpuInt8Linear, load_quantized, score
from replay_dflash_draft import propose


@torch.inference_mode()
def compare(directory, weights, target, capture):
    reference = load_quantized(directory, weights)
    quantized = load_quantized(directory, weights, cpu_int8=True)
    errors = []
    handles = []
    for name, module in quantized.named_modules():
        if isinstance(module, CpuInt8Linear):
            def observe(_layer, inputs, output, name=name, module=module):
                actual = module(inputs[0]).float()
                ref = output.float()
                errors.append(dict(layer=name, shape=list(inputs[0].shape),
                                   input_abs_max=inputs[0].abs().max().item(),
                                   relative_l2=((actual-ref).norm()/ref.norm()).item()))
            handles.append(reference.get_submodule(name).register_forward_hook(observe))
    tape = load_file(str(capture))
    truth = tape["next_tokens"][0]
    prompt = tape["input_ids"].shape[1] - len(truth) + 1
    features = torch.cat([tape[f"layer_{i}"][:, :prompt] for i in reference.cfg.target_layer_ids], dim=-1)
    with safe_open(target, framework="pt") as store:
        embedding = store.get_tensor("model.language_model.embed_tokens.weight")
        expected = propose(reference, embedding, features, int(truth[0]), head_rows=4)
        for handle in handles:
            handle.remove()
        actual = propose(quantized, embedding, features, int(truth[0]), head_rows=4)
    return dict(sample=capture.name, w8_bf16=expected, dynamic_int8=actual, same_input_errors=errors)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("draft", "weights", "target", "capture"):
        cli.add_argument(key, type=Path)
    cli.add_argument("--case", nargs=2, type=Path, action="append", metavar=("FEATURES", "AR4_REFERENCE"),
                     help="Test retaining fc and MLP down projections in BF16 on fixed anchors")
    args = cli.parse_args()
    torch.set_num_threads(3)
    report = compare(args.draft, args.weights, args.target, args.capture)
    if args.case:
        with torch.inference_mode():
            control = load_quantized(args.draft, args.weights)
            mixed = load_quantized(args.draft, args.weights, cpu_int8=True)
            for name, module in control.named_modules():
                if name == "fc" or name.endswith(".mlp.down_proj"):
                    mixed.set_submodule(name, module)
            with safe_open(args.target, framework="pt") as target:
                embedding = target.get_tensor("model.language_model.embed_tokens.weight")
                report["mixed_fc_down_cases"] = [score(mixed, embedding, *case) for case in args.case]
    print(json.dumps(report, indent=2))
