"""Apply HTP output grids to BF16 target captures and isolate their effect on DFlash."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import torch
from safetensors import safe_open
from safetensors.torch import load_file, save_file

from replay_dflash_draft import replay


def compare(capture, draft, target, grids, control, seed_path=None):
    tensors = load_file(str(capture))
    prompt = control["prompt_rows"]
    counts = {}
    if seed_path is not None:
        with safe_open(capture, framework="pt") as tape, safe_open(seed_path, framework="pt") as seed:
            if (seed.metadata()["revision"] != tape.metadata()["revision"]
                    or not torch.equal(seed.get_tensor("input_ids"), tensors["input_ids"][:, :1])):
                raise ValueError("Seed and target capture do not describe the same first token")
            for layer in grids:
                key = f"layer_{layer}"
                initial = seed.get_tensor(key)
                if initial.shape != (1, 1, 2048) or initial.dtype != tensors[key].dtype:
                    raise ValueError(f"Unexpected seed tensor for {key}")
                tensors[key][:, :1] = initial
    for layer, widths in grids.items():
        feature = tensors[f"layer_{layer}"]
        counts[layer] = {}
        # The stock HTP runner seeds KV at row zero and emits no feature there.
        sections = [("64", "64", slice(1, prompt)), ("1", "1", slice(prompt, None))]
        if seed_path is not None:
            sections.append(("seed", "1", slice(0, 1)))
        for label, width, selection in sections:
            original = feature[:, selection].float()
            scale, offset = widths[width]["scale"], widths[width]["offset"]
            codes = torch.round(original / scale) - offset
            decoded = ((codes.clamp(0, 65535) + offset) * scale).to(feature.dtype)
            counts[layer][label] = dict(values=codes.numel(), clipped=int(((codes < 0) | (codes > 65535)).sum()),
                                        changed_bf16=int((decoded != feature[:, selection]).sum()))
            feature[:, selection] = decoded
    with TemporaryDirectory(dir=capture.parent) as tmp:
        path = Path(tmp) / "grid.safetensors"
        save_file(tensors, str(path))
        measured = replay(draft, target, path, verifier_width=control["verifier_width"])
    if measured["reference_tokens"] != control["reference_tokens"] or measured["prompt_rows"] != prompt:
        raise ValueError("Control tape differs from intervention tape")
    return dict(counts=counts, control_rounds=control["rounds"], grid_rounds=measured["rounds"],
                control_accepted=control["accepted"], grid_accepted=measured["accepted"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("capture", "draft", "target", "grids", "control"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--seed", type=Path, help="Replace row zero with the separately computed seed on the AR1 grid")
    args = cli.parse_args()
    torch.set_num_threads(3)
    grid_report = json.loads(args.grids.read_text(encoding="utf-8"))
    print(json.dumps(compare(args.capture, args.draft, args.target, grid_report.get("feature_grids", grid_report),
                             json.loads(args.control.read_text()), args.seed), indent=2))
