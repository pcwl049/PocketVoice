"""Decode four device execution logs with their matching QAIRT HTP schematics."""
import argparse
import json
from pathlib import Path
import subprocess


def decode(execution, compiled, viewer, reader, output):
    viewer, reader = viewer.resolve(strict=True), reader.resolve(strict=True)
    output.mkdir(parents=True, exist_ok=False)
    config = (output / "reader-config.json").resolve()
    config.write_text(json.dumps({"features": {"memory_info": True}}), encoding="utf-8")
    for arm in ("slots-64", "slots-128", "ar1-tapped", "ar1-kv-a8"):
        graph = "layer0_ar1" if arm.startswith("slots-") else "decoder_ar1"
        schematic = (compiled / arm / f"{graph}_schematic.bin").resolve(strict=True)
        log = (execution / arm / "qnn-profiling-data.log").resolve(strict=True)
        folder = output / arm
        folder.mkdir()
        with (folder / "reader.log").open("wb") as stream:
            subprocess.run([viewer, "--reader", reader, "--config", config, "--schematic", schematic,
                            "--input_log", log, "--output", "chrometrace.json"], cwd=folder,
                           stdout=stream, stderr=subprocess.STDOUT, check=True)
        trace = folder / "chrometrace.json"
        if not trace.is_file() or not trace.stat().st_size:
            raise ValueError(f"Reader produced no execution trace for {arm}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("execution", "compiled", "viewer", "reader", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    decode(args.execution, args.compiled, args.viewer, args.reader, args.output)
