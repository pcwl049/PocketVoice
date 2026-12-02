"""Cross the final AR1/AR4 U16 grids on captured Qwen 1.7B false accepts."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


def output_grid(metadata, graph_name):
    graphs = json.loads(metadata.read_text(encoding="utf-8"))["info"]["graphs"]
    graph, = [g["info"] for g in graphs if g["info"]["graphName"] == graph_name]
    port, = [t["info"] for t in graph["graphOutputs"] if t["info"]["name"] == "hidden_out"]
    if port["dataType"] != "QNN_DATATYPE_UFIXED_POINT_16" or port["dimensions"][-1] != 2048:
        raise ValueError("Unexpected final hidden ABI")
    params = port["quantizeParams"]["scaleOffset"]
    return np.float32(params["scale"]), int(params["offset"])


def full_vocabulary(hidden, weights, norm, correct, wrong):
    row = hidden.astype(np.float64)
    projected = row * norm / np.sqrt(np.mean(row * row) + 1e-6)
    scores = np.empty(len(weights), dtype=np.float64)
    for start in range(0, len(weights), 512):
        block = weights[start:start+512].astype(np.float64)
        scores[start:start+len(block)] = block @ projected
    order = np.argsort(-scores, kind="stable")
    return dict(top5=[dict(token=int(i), score=float(scores[i])) for i in order[:5]],
                correct_rank=int(np.flatnonzero(order == correct)[0]) + 1,
                wrong_rank=int(np.flatnonzero(order == wrong)[0]) + 1,
                correct_minus_wrong=float(scores[correct] - scores[wrong]))


def replay(capture, grids, weights, norm, full=False):
    data = json.loads(capture.read_text(encoding="utf-8"))
    raw = capture.with_name(data["file"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != data["sha256"]:
        raise ValueError("Window payload differs from capture manifest")
    index, wrong, shadow_token, correct = data["false_accept"]
    if wrong != shadow_token or wrong == correct:
        raise ValueError("Capture does not contain the expected false acceptance")
    intervals = {}
    arms = {}
    ranking = {}
    for mode, head in data["head"].items():
        hidden = np.frombuffer(raw, "<f4", count=2048, offset=head["byte_offset"])
        if full:
            ranking[mode] = full_vocabulary(hidden, weights, norm, correct, wrong)
        ids = sorted({correct, wrong} | {c["token"] for c in head["candidates"]})
        projection = weights[ids].astype(np.float32)
        arms[mode] = {}
        for target, (scale, offset) in grids.items():
            rounded = np.rint(hidden / scale) - np.float32(offset)
            codes = np.clip(rounded, 0, 65535)
            values = (codes + np.float32(offset)) * scale
            mean = np.add.accumulate(values * values / np.float32(values.size))[-1]
            inverse = np.float32(1) / np.sqrt(mean + np.float32(1e-6))
            scores = dict(zip(ids, np.add.accumulate(projection * values * inverse * norm, axis=1)[:, -1]))
            if mode == target:
                if not np.array_equal(hidden, values) or any(
                    abs(float(scores[c["token"]]) - c["rerank_score"]) >= 1e-5 for c in head["candidates"]
                ):
                    raise ValueError(f"Failed to reproduce captured {mode} hidden or scores")
                # Closed rounding cells, extended at saturation. A small FP32 tolerance
                # on each side keeps near-touching cells out of the disjoint count.
                centers = (codes.astype(np.float64) + offset) * float(scale)
                tolerance = 4 * np.finfo(np.float32).eps * np.maximum(1., np.abs(centers))
                lo = np.where(codes == 0, -np.inf, centers - float(scale)/2 - tolerance)
                hi = np.where(codes == 65535, np.inf, centers + float(scale)/2 + tolerance)
                intervals[mode] = lo, hi
            arms[mode][target] = dict(correct_minus_wrong=float(scores[correct]) - float(scores[wrong]),
                                      clipped=int(np.count_nonzero(codes != rounded)))
    nlo, nhi = intervals["native"]
    slo, shi = intervals["shadow"]
    gap = np.maximum(0, np.maximum(slo - nhi, nlo - shi))
    result = dict(index=index, correct=correct, wrong=wrong, arms=arms,
                disjoint_cells=int(np.count_nonzero(gap)), max_cell_gap=float(gap.max()))
    if full:
        result["full_vocab_fp64"] = ranking
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("captures", type=Path, help="Directory of phone/*.window.json captures and raw payloads")
    cli.add_argument("bundle", type=Path, help="Directory containing embedding.fp16 and norm.raw")
    cli.add_argument("ar1_metadata", type=Path)
    cli.add_argument("ar4_metadata", type=Path)
    cli.add_argument("--full-vocab", action="store_true", help="Rank all 151936 embeddings on each captured Head input")
    args = cli.parse_args()
    grids = {"native": output_grid(args.ar1_metadata, "layer0_ar1"),
             "shadow": output_grid(args.ar4_metadata, "decoder_ar4")}
    weights = np.memmap(args.bundle / "embedding.fp16", mode="r", dtype="<f2", shape=(151936, 2048))
    norm = np.fromfile(args.bundle / "norm.raw", dtype="<f4").reshape(2048)
    captures = sorted(args.captures.glob("*.window.json"))
    if not captures:
        cli.error("No captured windows found")
    print(json.dumps({p.name: replay(p, grids, weights, norm, args.full_vocab) for p in captures}, indent=2))
