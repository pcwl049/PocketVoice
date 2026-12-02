"""Pack DFlash linear weights as signed W8 and compare AR4 proposals on frozen tapes."""
import argparse
import json
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import save_file, load_file

from model.config import DraftConfig
from model.dflash import DFlashDraft
from replay_dflash_draft import propose


def pack_weights(source, output):
    packed = {}
    with safe_open(source, framework="pt") as tensors:
        for name in tensors.keys():
            weight = tensors.get_tensor(name)
            if weight.ndim != 2:
                packed[name] = weight
                continue
            values = weight.float()
            scale = values.abs().amax(dim=1, keepdim=True) / 127
            scale.masked_fill_(scale == 0, 1)
            packed[name] = (values / scale).round().clamp_(-127, 127).to(torch.int8)
            packed[name + ".scale"] = scale
    save_file(packed, str(output))


class CpuInt8Linear(torch.ao.nn.quantized.dynamic.Linear):
    def forward(self, x):
        return super().forward(x.float()).to(x.dtype)


def load_quantized(directory, path, cpu_int8=False):
    draft = DFlashDraft(DraftConfig.load(directory / "config.json")).to(torch.bfloat16)
    with safe_open(path, framework="pt") as tensors:
        for name, dest in draft.state_dict().items():
            values = tensors.get_tensor(name)
            if values.dtype == torch.int8:
                scale = tensors.get_tensor(name + ".scale")
                if cpu_int8:
                    module_name = name.removesuffix(".weight")
                    layer = draft.get_submodule(module_name)
                    scale = scale.flatten()
                    quant = torch.quantize_per_channel(values.float() * scale[:, None], scale,
                                torch.zeros_like(scale, dtype=torch.long), 0, torch.qint8)
                    if not torch.equal(quant.int_repr(), values):
                        raise ValueError(f"Changed W8 codes during kernel packing: {name}")
                    replacement = CpuInt8Linear(layer.in_features, layer.out_features, bias_=layer.bias is not None)
                    bias = tensors.get_tensor(module_name + ".bias").float() if layer.bias is not None else None
                    replacement.set_weight_bias(quant, bias)
                    draft.set_submodule(module_name, replacement)
                    continue
                values = values.float() * scale
            dest.copy_(values)
    return draft.eval()


def score(draft, weight, capture, reference):
    tape = load_file(str(capture))
    truth = tape["next_tokens"][0].tolist()
    baseline = json.loads(reference.read_text())
    features = torch.cat([tape[f"layer_{i}"] for i in draft.cfg.target_layer_ids], dim=-1)
    prompt = features.shape[1] - len(truth) + 1
    if (truth != baseline["reference_tokens"] or prompt != baseline["prompt_rows"]
            or baseline["verifier_width"] != 4):
        raise ValueError("Reference does not describe this AR4 tape")
    rounds = []
    for row in baseline["rounds"]:
        index = row["anchor_index"]
        predicted = propose(draft, weight, features[:, :prompt+index], truth[index], head_rows=4)
        expected = truth[index+1:index+5]
        accepted = next((i for i, (a, b) in enumerate(zip(predicted, expected)) if a != b), len(expected))
        rounds.append(dict(anchor=index, bf16=row["candidates"], w8=predicted, eligible=len(expected),
                           bf16_accepted=row["accepted"], w8_accepted=accepted))
    return dict(capture=capture.name, rounds=rounds)


@torch.inference_mode()
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("draft", "target", "packed"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--case", type=Path, nargs=2, action="append", required=True)
    args = parser.parse_args()
    torch.set_num_threads(3)
    if args.packed.exists():
        parser.error("Choose a new path for packed weights")
    source = args.draft / "model.safetensors"
    pack_weights(source, args.packed)
    draft = load_quantized(args.draft, args.packed)
    with safe_open(args.target, framework="pt") as target:
        weight = target.get_tensor("model.language_model.embed_tokens.weight")
        cases = [score(draft, weight, *case) for case in args.case]
    print(json.dumps(dict(format="W8 per output channel, FP32 scale, BF16 replay, fixed BF16 anchors",
                          bf16_bytes=source.stat().st_size, packed_bytes=args.packed.stat().st_size,
                          cases=cases), indent=2))


if __name__ == "__main__":
    main()
