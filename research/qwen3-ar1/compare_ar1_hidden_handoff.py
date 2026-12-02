"""Compare the native FP32 hidden handoff with fused-graph arithmetic candidates."""
import argparse
import json
from pathlib import Path
import struct


def fp32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def port(path, group, name):
    graphs = json.loads(path.read_text(encoding="utf-8-sig"))["info"]["graphs"]
    graph, = [entry["info"] for entry in graphs if entry["info"]["graphName"].endswith("_ar1")]
    tensor, = [entry["info"] for entry in graph[group] if entry["info"]["name"] == name]
    params = tensor["quantizeParams"]
    if (tensor["dataType"] != "QNN_DATATYPE_UFIXED_POINT_16"
            or params["quantizationEncoding"] != "QNN_QUANTIZATION_ENCODING_SCALE_OFFSET"
            or tensor["dimensions"] != [1, 1, 1024]):
        raise ValueError(f"Unexpected hidden port: {path}/{name}")
    return params["scaleOffset"]


def reference_codes(source, target):
    from_scale, to_scale = fp32(source["scale"]), fp32(target["scale"])
    for code in range(65536):
        centered = code + source["offset"]
        converted = fp32(fp32(centered * from_scale) / to_scale)
        yield min(65535, max(0, round(converted) - target["offset"]))


def compare(source, target):
    from_scale, to_scale = fp32(source["scale"]), fp32(target["scale"])
    from_offset, to_offset = source["offset"], target["offset"]
    fp32_ratio = fp32(from_scale / to_scale)

    def encode(value):
        return min(65535, max(0, round(value) - to_offset))

    result = {
        name: {"differences": 0, "first": []}
        for name in ("identity", "binary64_ratio", "binary32_ratio")
    }
    for code, reference in enumerate(reference_codes(source, target)):
        centered = code + from_offset
        for name, actual in (
            ("identity", code),
            ("binary64_ratio", encode(centered * (from_scale / to_scale))),
            ("binary32_ratio", encode(fp32(centered * fp32_ratio))),
        ):
            if actual != reference:
                result[name]["differences"] += 1
                if len(result[name]["first"]) < 8:
                    result[name]["first"].append([code, reference, actual])
    return {"source": source, "target": target, "codes": 65536, "candidates": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("producer", type=Path, help="Context metadata with AR1 hidden_out")
    parser.add_argument("consumer", type=Path, help="Context metadata with AR1 hidden input")
    args = parser.parse_args()
    source = port(args.producer, "graphOutputs", "hidden_out")
    target = port(args.consumer, "graphInputs", "hidden")
    print(json.dumps(compare(source, target), indent=2))


if __name__ == "__main__":
    main()
