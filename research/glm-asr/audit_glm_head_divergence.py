"""Score the same normalized GLM hidden row with the native and original Heads."""
import argparse
import json
from pathlib import Path

import numpy as np
from safetensors import safe_open
import torch


def summary(scores, correct, observed):
    scores = np.asarray(scores)
    order = np.argsort(-scores, kind="stable")
    return dict(top5=[[int(i), float(scores[i])] for i in order[:5]],
                reference_rank=1+int(np.count_nonzero(scores > scores[correct])),
                observed_rank=1+int(np.count_nonzero(scores > scores[observed])),
                reference_minus_observed=float(scores[correct]-scores[observed]),
                maxima=int(np.count_nonzero(scores == scores[order[0]])))


def compare(capture, reference, checkpoint, projection):
    hidden = np.fromfile(capture/"head-input.f32", "<f4").reshape(2048)
    native = np.fromfile(capture/"head-logits.f32", "<f4").reshape(59264)
    observed, correct = 43754, 7760
    data = json.loads(reference.read_text(encoding="utf-8"))
    case, = [r for r in data["cases"] if r["id"] == "01088"]
    log = (capture/"01088.log").read_text(encoding="utf-8-sig").splitlines()
    tape = [tuple(map(int, line.split(",")[1:])) for line in log if line.startswith("token,")]
    expected = list(enumerate(case["arms"][projection]["tokens"]))
    if (tape != expected or [x for x in log if x.startswith("stop,")] != ["stop,eos"]
            or tape[3][1] != observed or int(native.argmax()) != observed):
        raise ValueError("Captured head and output did not reproduce the matching HTP run")
    if not np.isfinite(hidden).all() or not np.isfinite(native).all():
        raise ValueError("Captured nonfinite values")
    if (checkpoint/"REVISION.txt").read_text().strip() != "d17ac1a44329454bbb989fe0c1a4ef88eb028689":
        raise ValueError("Unexpected GLM checkpoint")
    torch.set_num_threads(3)
    full = []
    with safe_open(checkpoint/"model.safetensors", framework="pt") as model:
        weight = model.get_slice("language_model.lm_head.weight")
        state = torch.from_numpy(hidden)
        for start in range(0, len(native), 2048):
            full.append(weight[start:start+2048].to(torch.float32) @ state)
    return dict(wav="ascend-01088-0.wav", token_index=3, input_projection=projection,
                reference=correct, observed=observed, tokens=[t for _,t in tape],
                htp_head=summary(native,correct,observed),
                fp32_head_same_hidden=summary(torch.cat(full).numpy(),correct,observed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("capture", "reference", "checkpoint"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--projection", choices=("stock", "bf16"), required=True)
    args = parser.parse_args()
    print(json.dumps(compare(args.capture, args.reference, args.checkpoint, args.projection), indent=2))
