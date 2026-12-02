"""Recompute frozen block-six HTP replay scores from archived outputs."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from compare_tail_window import compare


def audit(captures, bundle, manifest, single_row=False, input_grid_roundtrip=False):
    expected = json.loads(manifest.read_text(encoding="utf-8"))["models"]["17-256"]["bundle"]
    for name in ("embedding.fp16", "norm.raw"):
        with (bundle / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected[name]:
                raise ValueError(f"Wrong frozen asset: {name}")
    weights = np.memmap(bundle / "embedding.fp16", mode="r", dtype="<f2", shape=(151936, 2048))
    norm = np.fromfile(bundle / "norm.raw", "<f4").reshape(2048)
    entries = sorted(captures.glob("*.window.json"))
    if not entries:
        raise ValueError("No frozen tail captures")
    cases = {}
    for path in entries:
        compare(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        case = path.name.split(".")[0]
        graph = data["graphs"][-1 if input_grid_roundtrip else 0]
        index, wrong, _, correct = data["false_accept"]
        cases[case] = (graph, index - graph["index"], correct, wrong, path.with_name(data["file"]).read_bytes())

    swap = "native-history" if single_row else "native-hidden"
    folder = captures / ("native-history" if single_row else "hidden-swap")
    if input_grid_roundtrip:
        swap = "input-grid-roundtrip"
        folder = captures / swap
    output = (folder / "output.bin").read_bytes()
    seen = {}
    scores = {}
    end = 0
    for line in (folder / "replay.log").read_text(encoding="utf-8-sig").splitlines():
        if not line.startswith("replay,"):
            continue
        _, label, name, start, length, scale, bias, *dims = line.split(",")
        role = "stock" if label.endswith("-stock") else swap
        case = label.removesuffix("-" + role)
        if case not in cases:
            raise ValueError(f"Unexpected replay arm: {label}")
        graph, lane, correct, wrong, capture = cases[case]
        ports = {p["name"]: p for p in graph["ports"][12:]}
        port = ports[name]
        size = int(length)
        if (int(start) != end or end + size > len(output)
                or (size, float.fromhex(scale), int(bias), list(map(int, dims))) !=
                (port["bytes"], port["scale"], port["quant_offset"], port["dims"])):
            raise ValueError(f"Unexpected extent or encoding at {label}/{name}")
        visited = seen.setdefault((case, role), [])
        if name in visited:
            raise ValueError(f"Duplicate replay port {label}/{name}")
        visited.append(name)
        buf = output[end:end+size]
        end += size
        if role == "stock":
            offset = port["byte_offset"]
            if buf != capture[offset:offset+size]:
                raise ValueError(f"Stock replay output differs at {label}/{name}")
        if name == "hidden_out":
            if single_row and role == swap:
                lane = 0
            x = (np.frombuffer(buf, "<u2").reshape(graph["width"], 2048)[lane].astype(np.float64)
                 + port["quant_offset"]) * port["scale"]
            pair = weights[[correct, wrong]].astype(np.float64) @ (x * norm / np.sqrt(np.mean(x*x) + 1e-6))
            scores.setdefault(case, {})[role] = float(pair[0] - pair[1])
    if end != len(output) or any(len(seen.get((name, role), [])) != 9 for name in cases
                                 for role in ("stock", swap)):
        raise ValueError("Incomplete block-six replay output")
    return {name: dict(correct=correct, wrong=wrong, stock_verified_ports=seen[name, "stock"],
                       correct_minus_wrong=scores[name])
            for name, (_, _, correct, wrong, _) in cases.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("captures", "bundle", "manifest"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--single-row", action="store_true", help="Check the AR4 lane-zero replay with native history")
    parser.add_argument("--input-grid-roundtrip", action="store_true", help="Check original AR1 with round-tripped inputs")
    args = parser.parse_args()
    if args.single_row and args.input_grid_roundtrip:
        parser.error("Choose one replay experiment")
    print(json.dumps(audit(args.captures, args.bundle, args.manifest, args.single_row, args.input_grid_roundtrip), indent=2))
