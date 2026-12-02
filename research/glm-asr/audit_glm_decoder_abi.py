"""Check the public Decoder and Head ports of frozen GLM Context binaries."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from verify_glm_bundle import check_file


WIDTHS = (1, 2, 4, 8)
BLOCKS = [f"{index:02d}" for index in range(7)]
KV = [f"{kind}_{layer}" for layer in range(4) for kind in ("key", "value")]


def contracts(manifest, width, head):
    dims = manifest["llama"]
    hidden = [1, width, dims["hidden_width"]]
    if head:
        return {"hidden": hidden}, {"logits": [1, width, dims["vocabulary"]]}
    rows = [1, dims["kv_heads"], width, dims["head_dim"]]
    history = [1, dims["kv_heads"], dims["slots"], dims["head_dim"]]
    rotary = [1, 1, width, dims["head_dim"]]
    return (dict(hidden=hidden, cos=rotary, sin=rotary,
                 attention_mask=[1, 1, width, dims["slots"] + width],
                 **{"past_" + key: history for key in KV}),
            dict(hidden_out=hidden, **{"new_" + key: rows for key in KV}))


def ports(graph, field, shapes, direction):
    actual = {}
    for item in graph[field]:
        tensor = item["info"]
        name = tensor["name"]
        if (name in actual or tensor["dimensions"] != shapes.get(name)
                or tensor["rank"] != len(shapes[name]) or tensor["type"] != "QNN_TENSOR_TYPE_APP_" + direction
                or tensor["dataFormat"] != "QNN_TENSOR_DATA_FORMAT_FLAT_BUFFER"
                or tensor["dataType"] != "QNN_DATATYPE_UFIXED_POINT_16"):
            raise ValueError(f"Unexpected {field} port in {graph['graphName']}: {name}")
        params = tensor["quantizeParams"]
        if params["quantizationEncoding"] != "QNN_QUANTIZATION_ENCODING_SCALE_OFFSET":
            raise ValueError(f"Unexpected quantization in {graph['graphName']}: {name}")
        enc = params["scaleOffset"]
        if not (math.isfinite(enc["scale"]) and enc["scale"] > 0 and isinstance(enc["offset"], int)):
            raise ValueError(f"Invalid affine encoding in {graph['graphName']}: {name}")
        actual[name] = (enc["scale"], enc["offset"], tensor["memType"])
    if actual.keys() != shapes.keys():
        raise ValueError(f"Missing {field} ports in {graph['graphName']}")
    return actual


def graph_name(block, width):
    if block == "head":
        return f"glm_head_ar{width}"
    return f"glm_decoder_{block}_" + ("128" if width == 1 else f"ar{width}")


def inspect(binary, digest, utility, output, manifest, block, widths):
    check_file(binary, digest)
    subprocess.run([utility, f"--context_binary={binary}", f"--json_file={output}"],
                   check=True, capture_output=True, text=True)
    info = json.loads(output.read_text(encoding="utf-8"))["info"]
    output.unlink()
    graphs = {graph["info"]["graphName"]: graph["info"] for graph in info["graphs"]}
    if set(graphs) != {graph_name(block, width) for width in widths} or info["numGraphs"] != len(widths):
        raise ValueError(f"Unexpected graph layout in {binary.name}")
    result = {}
    for width in widths:
        graph = graphs[graph_name(block, width)]
        inputs, outputs = contracts(manifest, width, block == "head")
        result[width] = {**ports(graph, "graphInputs", inputs, "WRITE"),
                         **ports(graph, "graphOutputs", outputs, "READ")}
    return result


def audit(args, manifest, output):
    sources = {1: manifest["graphs"]}
    for width in WIDTHS[1:]:
        flavor = f"ar{width}"
        records = manifest["verifier_bundles"][flavor]["graphs"]
        receipt = json.loads((args.verifier_receipts / flavor / "contexts.json").read_text(encoding="utf-8"))
        if receipt.keys() != records.keys() or any(digest != records[name]["sha256"]
                                                   for name, (_, digest) in receipt.items()):
            raise ValueError(f"Verifier source receipts differ for {flavor}")
        sources[width] = {key: dict(path=name, sha256=digest) for key, (name, digest) in receipt.items()}
    encoded = {}
    shared = manifest["shared_bundle"]["contexts"]
    for block in [*BLOCKS, "head"]:
        encoded[block] = {}
        for width in WIDTHS:
            entry = sources[width][graph_name(block, width)]
            binary = Path(entry["path"]) if width != 1 else args.bundle / entry["path"]
            encoded[block].update(inspect(binary, entry["sha256"], args.utility, output, manifest, block, (width,)))
        entry = shared[block]
        combined = inspect(args.shared / entry["path"], entry["sha256"], args.utility, output, manifest, block, (1, 4))
        if any(ports != encoded[block][width] for width, ports in combined.items()):
            raise ValueError(f"Shared Context changed the standalone port ABI: {block}")

    report = {}
    pairs = {}
    total_pairs = 0
    for width in WIDTHS:
        mismatches = dict(past_from_native=[], new_to_native_past=[], new_to_same_width_past=[])
        for block in BLOCKS:
            native = encoded[block][1]
            graph = encoded[block][width]
            for key in KV:
                past, new = "past_" + key, "new_" + key
                label = f"{block}/{key}"
                for direction, source, destination in (
                    ("past_from_native", native[past], graph[past]),
                    ("new_to_native_past", graph[new], native[past]),
                    ("new_to_same_width_past", graph[new], graph[past]),
                ):
                    pair = (*source[:2], *destination[:2])
                    pairs.setdefault(pair, f"ar{width}/{direction}/{label}")
                    total_pairs += 1
                    if source[:2] != destination[:2]:
                        mismatches[direction].append(label)
        report[f"ar{width}"] = mismatches
    result = dict(separate_contexts=32, shared_contexts=8, graphs=48, kv_ports_per_comparison=len(BLOCKS)*len(KV),
                affine_differences=report,
                head_logits_scale_offset={f"ar{width}": encoded["head"][width]["logits"][:2] for width in WIDTHS})
    if args.kv_encoding_pairs:
        with args.kv_encoding_pairs.open("x", encoding="utf-8") as stream:
            for pair, label in pairs.items():
                stream.write("\t".join(map(str, (label, *pair))) + "\n")
        result["kv_encoding_pairs"] = dict(transitions=total_pairs, distinct=len(pairs))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "bundle", "shared", "verifier-receipts", "utility", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--kv-encoding-pairs", type=Path, help="export distinct affine pairs for the NEON test")
    args = parser.parse_args()
    raw_manifest = args.manifest.read_bytes()
    manifest = json.loads(raw_manifest)
    with TemporaryDirectory(dir=args.output.parent) as temp:
        result = audit(args, manifest, Path(temp) / "metadata.json")
    with args.output.open("x", encoding="utf-8") as stream:
        receipt = dict(manifest_sha256=hashlib.sha256(raw_manifest).hexdigest(), **result)
        stream.write(json.dumps(receipt, indent=2) + "\n")
