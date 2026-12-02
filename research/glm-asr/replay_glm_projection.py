"""Cross captured GLM audio projections with the frozen BF16 decoder on ASCEND."""
import argparse
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from transformers import GlmAsrForConditionalGeneration
from transformers.modeling_outputs import BaseModelOutputWithPooling


@torch.inference_mode()
def replay(model, fixture, case, baseline, projections):
    ids = torch.tensor(np.fromfile(fixture/"prompt.i32", dtype="<i4"), dtype=torch.long)[None]
    slots = int((ids == model.config.audio_token_id).sum())
    if baseline["audio_projection_shape"] != [1, slots, 2048]:
        raise ValueError("Frozen prompt and projection shape disagree")
    first = baseline["first_divergent_index"]
    ref, other = case["bf16_tokens"], case["htp_tokens"]
    mel = torch.from_numpy(np.fromfile(fixture/"input_features.f32", dtype="<f4")).reshape(1, 128, -1)
    outputs = {}
    for arm, suffix, rows in (("bf16", "projected", slots), ("htp", "htp-projected", 375)):
        raw = np.fromfile(projections/f"{case['id']}-{suffix}.f32", dtype="<f4").reshape(rows, 2048)
        if not np.isfinite(raw[:slots]).all():
            raise ValueError("Invalid audio projection")
        features = torch.from_numpy(raw[:slots]).to(model.dtype)
        # get_audio_features returns only the valid rows in pooler_output. Keep the
        # model's own placeholder insertion, generation cursor and stopping logic.
        with patch.object(model.model, "get_audio_features",
                          return_value=BaseModelOutputWithPooling(pooler_output=features)) as capture:
            gen = model.generate(input_ids=ids, input_features=mel.to(model.dtype),
                                 attention_mask=torch.ones_like(ids), do_sample=False,
                                 max_new_tokens=min(32, 128-ids.numel()), return_dict_in_generate=True,
                                 output_scores=True)
            capture.assert_called_once()
        tokens = gen.sequences[0, ids.numel():].tolist()
        common = len(tokens) > first and tokens[:first] == ref[:first]
        margin = float(gen.scores[first][0, ref[first]] - gen.scores[first][0, other[first]]) if common else None
        if arm == "bf16" and (tokens != ref or margin != baseline["bf16_margin"]):
            raise ValueError("Frozen BF16 tokens or first divergent margin did not reproduce")
        outputs[arm] = dict(tokens=tokens, shared_prefix=common, bf16_minus_htp_margin=margin)
    return dict(id=case["id"], valid_rows=slots, first_divergent_index=first, native_htp_tokens=other,
                bf16_decoder=outputs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("checkpoint", "evidence", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    path = args.evidence
    projections = path/"first-divergence"
    baseline = json.loads((projections/"summary.json").read_text())
    paired = json.loads((path/"paired-bf16-score.json").read_text())
    revision = (args.checkpoint/"REVISION.txt").read_text().strip()
    if revision != baseline["checkpoint_revision"] or revision != paired["model_revision"]:
        raise ValueError("Unexpected GLM checkpoint")
    fixtures = {r["wav"]: path/"fixtures"/r["name"] for r in json.loads((path/"fixtures/manifest.json").read_text())}
    cases = {r["id"]: r for r in paired["rows"]}
    torch.set_num_threads(3)
    model = GlmAsrForConditionalGeneration.from_pretrained(args.checkpoint, local_files_only=True,
              dtype=torch.bfloat16, attn_implementation="eager").eval()
    rows = []
    for row in baseline["rows"]:
        case = cases[row["id"]]
        rows.append(replay(model, fixtures[case["wav"]], case, row, projections))
    args.output.write_text(json.dumps(dict(revision=revision, rows=rows), indent=2)+"\n")


if __name__ == "__main__":
    main()
