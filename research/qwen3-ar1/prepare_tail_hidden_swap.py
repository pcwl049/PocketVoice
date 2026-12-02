"""Prepare stock and native-hidden input bindings for the block-six U16 replayer."""
import argparse
import json
from pathlib import Path

import numpy as np

from compare_tail_window import compare


def prepare(manifests, output):
    output.mkdir()
    with (output/"inputs.bin").open("wb") as data, (output/"bindings.txt").open("w", newline="\n") as bindings:
        for path in manifests:
            compare(path)
            m = json.loads(path.read_text())
            raw = path.with_name(m["file"]).read_bytes()
            wide, *native = m["graphs"]
            ports = wide["ports"][:12]
            assert ports[0]["name"] == "hidden" and ports[-1]["name"] == "past_value_3"
            offsets = []
            for p in ports:
                offsets.append(data.tell())
                start = p["byte_offset"]
                data.write(raw[start:start+p["bytes"]])
            hidden = ports[0]
            codes = np.frombuffer(raw, "<u2", count=8192, offset=hidden["byte_offset"]).reshape(4, 2048).copy()
            for lane, row in enumerate(native):
                p, = [p for p in row["ports"] if p["name"] == "hidden"]
                values = np.frombuffer(raw, "<u2", count=2048, offset=p["byte_offset"]).astype(np.float64)
                values = (values+p["quant_offset"])*p["scale"]
                codes[lane] = np.clip(np.rint(values/hidden["scale"])-hidden["quant_offset"], 0, 65535)
            for role in ("stock", "native-hidden"):
                if role == "native-hidden":
                    offsets[0] = data.tell()
                    data.write(codes.astype("<u2").tobytes())
                bindings.write(path.name.split(".")[0]+"-"+role+"\n")
                for p, offset in zip(ports, offsets, strict=True):
                    bindings.write(f"{p['name']} {offset} {p['bytes']} {p['scale'].hex()} {p['quant_offset']}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("manifests", type=Path, nargs="+")
    args = parser.parse_args()
    prepare(args.manifests, args.output)
