"""Replay the archived GLM Head ranking changes using QAIRT DLC weights."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from qti.aisw.converters.common import modeltools

from audit_glm_decoder_abi import inspect


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def encoding(tensor):
    params = tensor.get_encoding().encInfo
    return params.scale, int(params.offset)


def read_rows(path, indices, dtype):
    reader = modeltools.IrDlcReader(str(path), disableLazyWeightLoading=True)
    graph = reader.get_ir_graph()
    fc, _ = graph.get_ops()
    hidden, weight = fc.inputs()
    logits, = fc.outputs()
    data = weight.get_data()
    if data.shape != (59264, 2048) or data.dtype != dtype:
        raise ValueError(f"Unexpected Head weights in {path}")
    return data[indices].copy(), (encoding(hidden), encoding(weight), encoding(logits))


def rounded_codes(values, grid):
    scale, offset = grid
    return np.rint(values / np.float32(scale)) - np.float32(offset)


def codes(values, grid):
    return rounded_codes(values, grid).clip(0, 65535).astype(np.int32)


def decoded(values, grid):
    scale, offset = grid
    return (values + offset).astype(np.float32) * np.float32(scale)


def audit(study, head, utility):
    root = Path(__file__).resolve().parent
    bundle = json.loads((root / "model-bundle-manifest.json").read_text(encoding="utf-8"))
    records = []
    for sample, folder in (("01088", "head-divergence"), ("01224", "head-divergence-01224")):
        evidence = json.loads((root / "evidence" / f"{sample}-head-cross.json").read_text(encoding="utf-8"))
        for row in evidence["cases"]:
            arm = row["input_projection"]
            capture = "device" if (sample, arm) == ("01088", "bf16") else arm
            records.append((sample, study / folder / capture, row))

    indices = sorted({row[key] for _, _, row in records for key in ("reference", "observed")})
    float_dlc = head / "glm_head_ar1.dlc"
    quant_dlc = head / "glm_head_ar1-w8a16.dlc"
    float_rows, _ = read_rows(float_dlc, indices, np.float32)
    quant_rows, (input_grid, weight_grid, output_grid) = read_rows(quant_dlc, indices, np.uint8)
    context = head / "layer0_w8a16.bin"
    asset = bundle["graphs"]["glm_head_ar1"]
    with TemporaryDirectory(dir=study) as temp:
        ports = inspect(context, asset["sha256"], utility, Path(temp) / "head.json", bundle, "head", (1,))[1]
    if ports["hidden"][:2] != input_grid or ports["logits"][:2] != output_grid:
        raise ValueError("DLC and deployed Context encodings differ")

    results = []
    for sample, capture, row in records:
        for filename, expected in row["capture_sha256"].items():
            if digest(capture / filename) != expected:
                raise ValueError(f"Capture digest differs: {capture / filename}")
        hidden = np.fromfile(capture / "head-input.f32", "<f4").reshape(2048)
        native = np.fromfile(capture / "head-logits.f32", "<f4").reshape(59264)
        if not np.isfinite(hidden).all() or not np.isfinite(native).all():
            raise ValueError(f"Nonfinite Head capture: {capture}")
        tokens = [row["reference"], row["observed"]]
        selection = [indices.index(token) for token in tokens]
        input_codes = codes(hidden, input_grid)
        output_codes = codes(native, output_grid)
        if not np.array_equal(decoded(output_codes, output_grid), native):
            raise ValueError(f"Captured logits are outside the Context encoding: {capture}")
        float_weight = float_rows[selection]
        quant_weight = quant_rows[selection].astype(np.int64) + weight_grid[1]
        original = float_weight @ hidden
        if abs(float(original[0] - original[1]) - row["fp32_head_same_hidden"]["reference_minus_observed"]) > 1e-4:
            raise ValueError(f"Float DLC rows do not reproduce the archived reference margin: {capture}")
        pre_clip = rounded_codes(hidden, input_grid)
        rounding_only = float_weight @ decoded(pre_clip, input_grid)
        input_only = float_weight @ decoded(input_codes, input_grid)
        accumulator = quant_weight @ (input_codes.astype(np.int64) + input_grid[1])
        input_and_weight = accumulator * (input_grid[0] * weight_grid[0])
        projected_codes = codes(input_and_weight.astype(np.float32), output_grid)
        projected = decoded(projected_codes, output_grid)
        stages = dict(float_dlc=original, a16_rounding_without_clipping=rounding_only,
                      a16_input=input_only, a16_input_w8_weights=input_and_weight,
                      requantized=projected, native=native[tokens])
        results.append(dict(id=sample, projection=row["input_projection"], token_index=row["token_index"],
                            token_pair=tokens, capture_sha256=row["capture_sha256"],
                            margin={key: float(scores[0]-scores[1]) for key, scores in stages.items()},
                            native_minus_simulated_codes=(output_codes[tokens] - projected_codes).tolist(),
                            input_clipped_low=int(np.count_nonzero(pre_clip < 0)),
                            input_clipped_high=int(np.count_nonzero(pre_clip > 65535)),
                            output_endpoint_counts=[int(np.count_nonzero(output_codes == end)) for end in (0, 65535)]))
    return dict(context_sha256=asset["sha256"], float_dlc_sha256=digest(float_dlc), w8_dlc_sha256=digest(quant_dlc),
                input_scale_offset=input_grid, weight_scale_offset=weight_grid, output_scale_offset=output_grid,
                cases=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("study", "head", "utility"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.study, args.head, args.utility), indent=2))
