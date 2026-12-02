"""Stage the common FP32 first-block fixtures for the H06 device comparisons."""
import argparse
from pathlib import Path, PurePosixPath
import shutil

import numpy as np


def bindings(directory):
    rows = {}
    for line in (directory / "validation.txt").read_text(encoding="utf-8").splitlines():
        entry = {key: Path(value) for key, value in (item.split(":=", 1) for item in line.split())}
        case = entry["hidden"].stem.removesuffix("_hidden")
        if case in rows:
            raise ValueError(f"Duplicate fixture {case}")
        rows[case] = entry
    return rows


def prepare(fixtures, destination, device_directory):
    short = bindings(fixtures / "short-slot-probe/ar1-plain")
    control = bindings(fixtures / "short-slot-control/ar1-plain")
    tapped = bindings(fixtures / "first-block-taps/ar1-tapped")
    if len(short) != 14 or short.keys() != control.keys() or not short.keys() <= tapped.keys():
        raise ValueError("The 14 matched H06 fixtures are required")
    names = {"hidden", "cos", "sin", "attention_mask"} | {
        f"past_{kind}_{i}" for i in range(4) for kind in ("key", "value")}
    for case in short:
        if any(rows[case].keys() != names for rows in (short, control, tapped)):
            raise ValueError(f"Missing or extra input at {case}")
        for name, path in control[case].items():
            wide = np.fromfile(path, dtype="<f4")
            if wide.tobytes() != tapped[case][name].read_bytes():
                raise ValueError(f"Different 128-slot inputs at {case}/{name}")
            if name.startswith("past_"):
                wide = wide.reshape(1, 8, 128, 128)[:, :, :64, :]
            elif name == "attention_mask":
                if wide.size != 129:
                    raise ValueError(f"Unexpected mask size at {case}")
                wide = np.concatenate((wide[:64], wide[-1:]))
            if wide.tobytes() != short[case][name].read_bytes():
                raise ValueError(f"Different logical inputs at {case}/{name}")
    for slots, rows in ((64, short), (128, control)):
        folder = f"slots-{slots}"
        (destination / folder).mkdir(parents=True, exist_ok=True)
        lines = []
        for case in short:
            fields = []
            for name, path in rows[case].items():
                filename = f"{case}_{name}.raw"
                shutil.copyfile(path, destination / folder / filename)
                fields.append(f"{name}:={device_directory / folder / filename}")
            lines.append(" ".join(fields))
        (destination / folder / "inputs.txt").write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("fixtures", type=Path, help="Archived pocketvoice-m2 directory")
    cli.add_argument("destination", type=Path)
    cli.add_argument("device_directory", type=PurePosixPath, help="Absolute staging directory on Android")
    args = cli.parse_args()
    if not args.device_directory.is_absolute():
        cli.error("Choose an absolute Android staging path")
    prepare(args.fixtures, args.destination, args.device_directory)
