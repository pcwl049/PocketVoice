"""Assemble a matched HTP capture and separate fixed seed for DFlash candidate replay."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import torch
from safetensors import safe_open
from safetensors.torch import save_file


def assemble(log, raw, reference, seed_path, grids, output):
    lines = log.read_text(encoding="utf-8-sig").splitlines()
    fields = [line.split(",") for line in lines]
    def records(key):
        return [row[1:] for row in fields if row[0] == key]

    with safe_open(reference, framework="pt") as ref, safe_open(seed_path, framework="pt") as seed:
        meta = ref.metadata()
        ids = ref.get_tensor("input_ids")
        truth = ref.get_tensor("next_tokens")
        prompt = ids.shape[1] - truth.shape[1] + 1
        tokens = truth[0].tolist()
        if (not tokens or tokens[-1] not in (151643, 151645) or ids[0, prompt:].tolist() != tokens[:-1]
                or seed.metadata()["revision"] != meta["revision"]
                or not torch.equal(seed.get_tensor("input_ids"), ids[:, :1])):
            raise ValueError("Mismatched target tape or seed")
        if (records("wav") != [[meta["wav"]]] or records("prompt_rows") != [[str(prompt)]]
                or records("stop") != [["eos"]]
                or [(int(i), int(t)) for i, t, _ in records("token")] != list(enumerate(tokens))):
            raise ValueError("Device WAV, prompt, tokens or EOS differ from the reference")
        layers = (1, 7, 13, 19, 25)
        rows = {i: [] for i in layers}
        for i in layers:
            initial = seed.get_tensor(f"layer_{i}")
            if initial.shape != (1, 1, 2048) or initial.dtype != torch.bfloat16 or not initial.isfinite().all():
                raise ValueError("Invalid initial feature")
            enc = grids[str(i)]["1"]
            codes = (torch.round(initial.float()/enc["scale"]) - enc["offset"]).clamp(0, 65535)
            rows[i].append(((codes + enc["offset"]) * enc["scale"]).to(torch.bfloat16))
    spans = [(pos, min(64, prompt-pos), 64) for pos in range(1, prompt, 64)]
    spans.extend((pos, 1, 1) for pos in range(prompt, ids.shape[1]))
    expected = [(i, pos, count, width) for pos, count, width in spans for i in layers]
    with raw.open("rb") as payload:
        if records("runner_exit_code") != [["0"]] or records("dflash_sha256") != [[hashlib.file_digest(payload, "sha256").hexdigest()]]:
            raise ValueError("Missing successful runner exit or mismatched device payload digest")
        payload.seek(0)
        for entry, span in zip(records("dflash_rows"), expected, strict=True):
            layer, pos, count, width, offset = map(int, entry[:5])
            scale, zero = float.fromhex(entry[5]), int(entry[6])
            if (layer, pos, count, width) != span or offset != payload.tell():
                raise ValueError("Missing, misplaced or overlapping feature rows")
            if grids[str(layer)][str(width)] != {"scale": scale, "offset": zero}:
                raise ValueError("Device feature grid differs from compiled metadata")
            codes = np.frombuffer(payload.read(count*2048*2), dtype="<u2").reshape(1, count, 2048)
            values = (codes.astype(np.float32) + np.float32(zero)) * np.float32(scale)
            rows[layer].append(torch.from_numpy(values).to(torch.bfloat16))
        if payload.read(1):
            raise ValueError("Extra data after the final feature row")
    tensors = {f"layer_{i}": torch.cat(parts, dim=1) for i, parts in rows.items()}
    save_file(dict(tensors, input_ids=ids, next_tokens=truth), str(output),
              metadata={**meta, "feature_source": "HTP U16; row zero uses a BF16 seed on the AR1 grid"})


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("log", "raw", "reference", "seed", "grid_report", "output"):
        cli.add_argument(key, type=Path)
    args = cli.parse_args()
    assemble(args.log, args.raw, args.reference, args.seed,
             json.loads(args.grid_report.read_text(encoding="utf-8"))["feature_grids"], args.output)
