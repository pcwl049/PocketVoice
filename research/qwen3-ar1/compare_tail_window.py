"""Compare the captured final-block rows of native AR1 and shadow AR4."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


def compare(path):
    manifest = json.loads(path.read_text())
    raw = path.with_name(manifest["file"]).read_bytes()
    if manifest["block"] != 6 or hashlib.sha256(raw).hexdigest() != manifest["sha256"]:
        raise ValueError("Wrong block or incomplete capture")
    wide, *native = manifest["graphs"]
    fault_index, wrong, shadow, correct = manifest["false_accept"]
    if wide["mode"] != "ar4" or shadow != wrong or correct == wrong:
        raise ValueError("Missing false accept in shadow window")
    def row(graph, name, lane):
        port, = [item for item in graph["ports"] if item["name"] == name]
        if port["dims"] != [1, graph["width"], 2048]:
            raise ValueError("Unexpected hidden layout")
        codes = np.frombuffer(raw, dtype="<u2", count=2048, offset=port["byte_offset"]+lane*4096)
        return (codes.astype(np.float32)+port["quant_offset"])*np.float32(port["scale"])
    rows = []
    for lane, narrow in enumerate(native):
        if (narrow["mode"] != "ar1" or narrow["width"] != 1 or narrow["index"] != wide["index"]+lane
                or narrow["slot"] != wide["slot"]+lane or lane >= wide["width"]):
            raise ValueError("Misaligned AR1 history")
        values = {}
        for port in ("hidden", "hidden_out"):
            a, b = row(narrow, port, 0), row(wide, port, lane)
            diff = b.astype(np.float64)-a
            values[port] = dict(relative_l2=float(np.linalg.norm(diff)/np.linalg.norm(a.astype(np.float64))),
                                max_abs=float(abs(diff).max()))
            if port == "hidden_out" and narrow["index"] == fault_index:
                for mode, vector in (("native", a), ("shadow", b)):
                    offset = manifest["head"][mode]["byte_offset"]
                    if vector.tobytes() != raw[offset:offset+8192]:
                        raise ValueError("Final-block output differs from Head input")
        rows.append(dict(index=narrow["index"], slot=narrow["slot"], lane=lane, **values))
    if not rows or rows[-1]["index"] != fault_index:
        raise ValueError("Window does not end at injected token")
    prefix = native[0]
    kv_differences = {}
    for port in wide["ports"]:
        name = port["name"]
        if not name.startswith("past_"):
            continue
        src, = [p for p in prefix["ports"] if p["name"] == name]
        if src["dims"] != port["dims"]:
            raise ValueError("KV layouts do not match")
        def codes(p):
            return np.frombuffer(raw, "<u2", count=p["bytes"]//2, offset=p["byte_offset"])
        units = (codes(src).astype(np.float64)+src["quant_offset"]) * src["scale"]/port["scale"]
        converted = np.clip(np.rint(units)-port["quant_offset"], 0, 65535)
        kv_differences[name] = int(np.count_nonzero(converted != codes(port)))
    return dict(source=path.name, sha256=manifest["sha256"], correct=correct, injected=wrong, window_start_kv_reencoded_differences=kv_differences, rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifests", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps([compare(p) for p in args.manifests], indent=2))
