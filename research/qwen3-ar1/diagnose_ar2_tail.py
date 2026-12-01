"""Replay archived AR2/256 Qwen tail failures and separate FP32 effects."""
import argparse
import json
from pathlib import Path, PureWindowsPath
import sys
from types import MethodType

import numpy as np
import onnxruntime as ort
import torch
from transformers import DynamicCache, Qwen3Config
from transformers.models.qwen3.modeling_qwen3 import Qwen3DecoderLayer, Qwen3RotaryEmbedding


START = 24
WIDTH = 2
SLOTS = 256
KV_NAMES = tuple(f"past_{kind}_{index}" for index in range(4) for kind in ("key", "value"))
INPUT_NAMES = ("hidden", "cos", "sin", "attention_mask", *KV_NAMES)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def measure(traces, config, layers, rope, causal_mask, decoder, failures, session):
    taps = {}
    handles = [
        layers[-1].post_attention_layernorm.register_forward_pre_hook(
            lambda _, args: taps.update(residual=args[0])),
        layers[-1].mlp.register_forward_hook(lambda _, args, output: taps.update(mlp=output)),
    ]
    reports = []
    try:
        for trace, hidden in traces:
            prompt, length = int(trace["prompt"]), int(trace["steps"])
            trace_failures = [failure for failure in failures if failure["wav"] == trace["wav"]]
            indices = torch.arange(length)[None]
            rotations = rope(hidden.float(), indices)
            mask = torch.full((length, length), float("-inf")).triu(1)[None, None]
            cache = [torch.zeros((1, 8, SLOTS, 128), dtype=hidden.dtype) for _ in KV_NAMES]
            if session is None:
                # Preserve the original FP32 RoPE inputs. Run the fixed graph's algebra
                # in FP64 with a dense causal mask, bypassing HF's float32 softmax.
                dense_mask = torch.nn.functional.pad(mask, (SLOTS, 0), value=float("-inf"))
                reference, *dense_kv = decoder(hidden, *(rotation[:, None].double() for rotation in rotations),
                                               dense_mask, *cache)
            else:
                dense_cache = DynamicCache(config=config)
                reference = hidden
                for layer in layers:
                    reference = layer(reference, attention_mask=mask, position_ids=indices,
                                      position_embeddings=rotations, past_key_values=dense_cache, use_cache=True)
                dense_kv = tuple(tensor for index in range(START, START + 4)
                                 for tensor in (dense_cache.layers[index].keys, dense_cache.layers[index].values))
            dense_taps = taps.copy()
            for target, source in zip(cache, dense_kv, strict=True):
                target[:, :, :prompt] = source[:, :, :prompt]
            for pos in range(prompt, max(failure["position"] for failure in trace_failures) + 1, WIDTH):
                valid = min(WIDTH, length - pos)
                window = torch.nn.functional.pad(hidden[:, pos:pos+valid], (0, 0, 0, WIDTH-valid))
                cos, sin = rope(window.float(), torch.arange(pos, pos + WIDTH)[None])
                inputs = (window, cos[:, None].to(hidden.dtype), sin[:, None].to(hidden.dtype),
                          causal_mask(pos, WIDTH, SLOTS), *cache)
                observed = decoder(*inputs)
                current = taps.copy()
                selected = [failure for failure in trace_failures if failure["position"] == pos]
                if selected:
                    same_history = [target.clone() for target in cache]
                    for target, dense in zip(same_history, dense_kv, strict=True):
                        target[:, :, :pos] = dense[:, :, :pos]
                    control = decoder(*inputs[:4], *same_history)
                    if session is not None:
                        onnx, = session.run(["hidden_out"], {name: x.numpy() for name, x in
                                                             zip(INPUT_NAMES, inputs, strict=True)})
                    for failure in selected:
                        _, lane, channel = failure["index"]
                        window_index = (0, lane, channel)
                        row = dict(wav=trace["wav"], position=pos, lane=lane, channel=channel,
                                   valid=lane < valid, comparison=failure["comparison"],
                                   pytorch=float(observed[0][window_index]),
                                   pytorch_dense_history=float(control[0][window_index]),
                                   pytorch_residual=float(current["residual"][window_index]),
                                   pytorch_mlp=float(current["mlp"][window_index]))
                        if lane < valid:
                            dense_index = (0, pos + lane, channel)
                            row.update(dense=float(reference[dense_index]),
                                       dense_residual=float(dense_taps["residual"][dense_index]),
                                       dense_mlp=float(dense_taps["mlp"][dense_index]))
                        if session is not None:
                            row["onnx"] = float(onnx[window_index])
                            row["strict_abs_error"] = failure["abs_error"]
                            row["strict_tolerance"] = failure["tolerance"]
                            comparisons = (("pytorch", "dense") if failure["comparison"] == "pytorch_vs_hf"
                                           else ("onnx", "pytorch"))
                            actual, expected = (row[key] for key in comparisons)
                            if (actual, expected) != (failure["actual"], failure["expected"]):
                                raise RuntimeError(f"Frozen values did not reproduce: {row}")
                        reports.append(row)
                for target, delta in zip(cache, observed[1:], strict=True):
                    target[:, :, pos:pos+valid] = delta[:, :, :valid]
    finally:
        for handle in handles:
            handle.remove()
    return reports


def rms_norm_in_input_dtype(module, hidden):
    mean_square = hidden.square().mean(dim=-1, keepdim=True)
    return module.weight * (hidden * torch.rsqrt(mean_square + module.variance_epsilon))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("checkpoint", "graph-modules", "traces", "short-traces", "parity", "onnx", "output"):
        cli.add_argument(f"--{arg}", type=Path, required=True)
    args = cli.parse_args()
    sys.path[:0] = [str(args.graph_modules), str(args.checkpoint)]
    from checkpoint import Checkpoint
    from decoder_graph import DecoderBlock, causal_mask

    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    dataset = read_json(args.traces / "manifest.json")
    parity = read_json(args.parity)
    if (parity["width"], parity["capacity"], parity["start"]) != (WIDTH, SLOTS, START):
        raise ValueError("Parity receipt uses different graph geometry")
    failures = parity["failures"]
    if not failures or any(case["port"] != "hidden_out" for case in failures):
        raise ValueError("Expected hidden-output failures in the frozen receipt")
    windows = []
    for trace in dataset:
        if any(row["wav"] == trace["wav"] for row in failures):
            name = PureWindowsPath(trace["file"]).name
            source = args.short_traces if name.startswith("trace-") else args.traces
            with np.load(source / name, allow_pickle=False) as data:
                windows.append((trace, torch.from_numpy(data[f"layer_{START}"]).float().contiguous()))
    config = read_json(args.checkpoint / "config.json")["text_config"]
    config["rope_theta"] = config.pop("rope_parameters")["rope_theta"]
    config = Qwen3Config(**config)
    config._attn_implementation = "eager"
    layers = []
    with Checkpoint(args.checkpoint / "model.safetensors") as checkpoint:
        for index in range(START, START + 4):
            layer = Qwen3DecoderLayer(config, index).float().eval()
            prefix = f"model.language_model.layers.{index}."
            layer.load_state_dict({key[len(prefix):]: checkpoint.get_tensor(key)
                                   for key in checkpoint.keys() if key.startswith(prefix)})
            layers.append(layer)
    rope = Qwen3RotaryEmbedding(config).float().eval()
    decoder = DecoderBlock(layers).eval()
    options = ort.SessionOptions()
    options.intra_op_num_threads = parity["ort_threads"]
    options.inter_op_num_threads = 1
    options.graph_optimization_level = getattr(ort.GraphOptimizationLevel, parity["ort_level"])
    options.add_session_config_entry("session.disable_prepacking", str(int(parity["disable_prepacking"])))
    session = ort.InferenceSession(str(args.onnx), sess_options=options, providers=["CPUExecutionProvider"])
    with torch.inference_mode():
        fp32 = measure(windows, config, layers, rope, causal_mask, decoder, failures, session)
        if len(fp32) != len(failures):
            raise RuntimeError("Some archived failure coordinates were not replayed")
        del session
        decoder.double()
        for layer in layers:
            for norm in (layer.input_layernorm, layer.post_attention_layernorm,
                         layer.self_attn.q_norm, layer.self_attn.k_norm):
                norm.forward = MethodType(rms_norm_in_input_dtype, norm)
        fp64 = measure([(row, hidden.double()) for row, hidden in windows], config, layers, rope,
                       causal_mask, decoder, failures, None)
    for standard, reference in zip(fp32, fp64, strict=True):
        standard["fp64"] = {key: reference[key] for key in
                            ("pytorch", "pytorch_dense_history", "dense") if key in reference}
    args.output.write_text(json.dumps(fp32, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
