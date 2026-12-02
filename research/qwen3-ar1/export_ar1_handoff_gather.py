"""Export HTP controls for the exact AR1 hidden handoff."""
import argparse
from pathlib import Path

import numpy as np
from onnx import TensorProto, checker, helper, numpy_helper, save

from compare_ar1_hidden_handoff import port, reference_codes


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("producer", type=Path)
    cli.add_argument("consumer", type=Path)
    cli.add_argument("output", type=Path)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--u16-ports", action="store_true")
    mode.add_argument("--qdq-ports", action="store_true")
    args = cli.parse_args()
    source = port(args.producer, "graphOutputs", "hidden_out")
    target = port(args.consumer, "graphInputs", "hidden")
    table = np.fromiter(reference_codes(source, target), dtype="<i4", count=65536)
    shape = [1, 1, 1024]
    use_u16 = args.u16_ports or args.qdq_ports
    dtype = "<u2" if use_u16 else "<i4"
    port_type = TensorProto.UINT16 if use_u16 else TensorProto.INT32
    constants = [numpy_helper.from_array(table, "codebook")]
    opset = 17
    nodes = [helper.make_node("Gather", ["codebook", "indices"], ["codes"], axis=0)]
    if args.u16_ports:
        nodes = [
            helper.make_node("Cast", ["indices"], ["indices_i32"], to=TensorProto.INT32),
            helper.make_node("Gather", ["codebook", "indices_i32"], ["codes_i32"], axis=0),
            helper.make_node("Cast", ["codes_i32"], ["codes"], to=TensorProto.UINT16),
        ]
    if args.qdq_ports:
        opset = 21
        constants = [
            numpy_helper.from_array(np.asarray(source["scale"], dtype="<f4"), "from_scale"),
            numpy_helper.from_array(np.asarray(-source["offset"], dtype="<u2"), "from_zero"),
            numpy_helper.from_array(np.asarray(target["scale"], dtype="<f4"), "to_scale"),
            numpy_helper.from_array(np.asarray(-target["offset"], dtype="<u2"), "to_zero"),
        ]
        nodes = [
            helper.make_node("DequantizeLinear", ["indices", "from_scale", "from_zero"], ["physical"]),
            helper.make_node("QuantizeLinear", ["physical", "to_scale", "to_zero"], ["codes"]),
        ]
    graph = helper.make_graph(
        nodes,
        "ar1_handoff_gather",
        [helper.make_tensor_value_info("indices", port_type, shape)],
        [helper.make_tensor_value_info("codes", port_type, shape)],
        constants,
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", opset)], ir_version=8)
    checker.check_model(model)
    args.output.mkdir(exist_ok=True)
    save(model, args.output / "ar1_handoff_gather.onnx")
    table.astype(dtype).tofile(args.output / "expected.raw")
    inputs = []
    for start in range(0, 65536, shape[-1]):
        name = f"indices-{start:05d}.raw"
        np.arange(start, start + shape[-1], dtype=dtype).tofile(args.output / name)
        inputs.append(f"indices:={name}")
    (args.output / "inputs.txt").write_text("\n".join(inputs) + "\n", encoding="ascii")


if __name__ == "__main__":
    main()
