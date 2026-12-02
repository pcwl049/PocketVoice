"""Rebind the fault row with its exact-position native history in the AR4 tail."""
import argparse
import json
from pathlib import Path

import numpy as np

from compare_tail_window import compare


def view(payload, p):
    return np.frombuffer(payload, "<u2", count=p["bytes"]//2, offset=p["byte_offset"]).reshape(p["dims"])


def reencode(codes, source, dest):
    values = (codes.astype(np.float64) + source["quant_offset"]) * source["scale"]
    rounded = np.rint(values / dest["scale"]) - dest["quant_offset"]
    return np.clip(rounded, 0, 65535).astype("<u2"), int(np.count_nonzero((rounded < 0) | (rounded > 65535)))


def prepare_roundtrip(manifests, output):
    output.mkdir()
    report = {}
    with (output/"inputs.bin").open("wb") as data, (output/"bindings.txt").open("w", newline="\n") as bindings:
        for path in manifests:
            compare(path)
            m = json.loads(path.read_text())
            raw = path.with_name(m["file"]).read_bytes()
            wide, native = m["graphs"][0], m["graphs"][-1]
            wide_ports = {p["name"]: p for p in wide["ports"][:12]}
            name = path.name.split(".")[0]
            changed = {}
            report[name] = dict(slot=native["slot"], inputs=changed)
            for role in ("stock", "input-grid-roundtrip"):
                bindings.write(f"{name}-{role}\n")
                for port in native["ports"][:12]:
                    key = port["name"]
                    before = view(raw, port)
                    codes = before
                    if role != "stock":
                        grid = wide_ports[key]
                        crossed, clipped_out = reencode(before, port, grid)
                        codes, clipped_back = reencode(crossed, grid, port)
                        changed[key] = dict(changed_codes=int(np.count_nonzero(codes != before)),
                                            clipped_out=clipped_out, clipped_back=clipped_back)
                    offset = data.tell()
                    data.write(codes.tobytes())
                    bindings.write(f"{key} {offset} {port['bytes']} {port['scale'].hex()} {port['quant_offset']}\n")
    (output/"input-audit.json").write_text(json.dumps(report, indent=2)+"\n")


def prepare(manifests, output):
    output.mkdir()
    report = {}
    with (output/"inputs.bin").open("wb") as data, (output/"bindings.txt").open("w", newline="\n") as bindings:
        for path in manifests:
            compare(path)
            m = json.loads(path.read_text())
            raw = path.with_name(m["file"]).read_bytes()
            wide, *native = m["graphs"]
            ports = {p["name"]: p for p in wide["ports"][:12]}
            last = {p["name"]: p for p in native[-1]["ports"][:12]}
            name = path.name.split(".")[0]
            report[name] = dict(target_slot=native[-1]["slot"], original_lane=native[-1]["slot"]-wide["slot"],
                                reencode_clipped={})
            for role in ("stock","native-history"):
                bindings.write(f"{name}-{role}\n")
                for key,p in ports.items():
                    codes = view(raw,p).copy()
                    if role == "native-history":
                        mapped,clipped = reencode(view(raw,last[key]),last[key],p)
                        report[name]["reencode_clipped"][key] = clipped
                        if key.startswith("past_"):
                            codes = mapped
                        elif key=="attention_mask":
                            codes[0,0,0,:257] = mapped.reshape(257)
                        elif key in ("cos","sin"):
                            codes[0,0,0] = mapped.reshape(128)
                        elif key=="hidden":
                            codes[0,0] = mapped.reshape(2048)
                        else:
                            raise ValueError(f"Unexpected input {key}")
                    offset = data.tell()
                    data.write(codes.tobytes())
                    bindings.write(f"{key} {offset} {p['bytes']} {p['scale'].hex()} {p['quant_offset']}\n")
    (output/"input-audit.json").write_text(json.dumps(report,indent=2)+"\n")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("manifests", nargs="+", type=Path)
    cli.add_argument("--input-grid-roundtrip", action="store_true", help="Round trip native input codes via the AR4 grid")
    args = cli.parse_args()
    write = prepare_roundtrip if args.input_grid_roundtrip else prepare
    write(args.manifests, args.output)
