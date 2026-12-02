"""Derive the paired final-block diagnostic from the archived block-0 capture."""
import argparse
from pathlib import Path
import shutil


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"Unexpected archived capture source near {old}")
    return text.replace(old, new)


def prepare(archive, bridge, output):
    runner = (archive / "strict-window.cc").read_text(encoding="utf-8")
    for old, new in [
        ("i==0 ? capture : nullptr", "i+1==blocks.size() ? capture : nullptr"),
        ("captureRound && b==0", "captureRound && b+1==blocks.size()"),
        ("!nativeShadowHead || usesNative(0)", "!nativeShadowHead || usesNative(blockCount-1)"),
        ("native Head and AR4 block 0", "native Head and final AR4 block"),
        ("capture.open(capturePath", 'std::cout<<"snapshot_block,"<<blockCount-1<<\'\\n\';\n            capture.open(capturePath'),
    ]:
        runner = replace_once(runner, old, new)
    driver = (archive / "pocketvoice-qwen17-strict-window-device.py").read_text(encoding="utf-8")
    marker = '                    manifest = { "file":capture.name'
    driver = replace_once(driver, marker, '''                    import struct
                    if result.stdout.splitlines().count("snapshot_block,6") != 1:
                        raise ValueError("Expected one final-block capture")
                    with capture.open("rb") as payload:
                        for role, graph, row in (("native", records[-1], 0), ("shadow", records[0], lane)):
                            port, = [p for p in graph["ports"] if p["name"] == "hidden_out"]
                            if port["dims"] != [1, graph["width"], 2048]:
                                raise ValueError("Unexpected final hidden dimensions")
                            payload.seek(port["byte_offset"] + row * 2048 * 2)
                            codes = struct.unpack("<2048H", payload.read(2048 * 2))
                            decoded = struct.pack("<2048f", *((c + port["quant_offset"]) * port["scale"] for c in codes))
                            payload.seek(heads[role]["byte_offset"])
                            if payload.read(2048 * 4) != decoded:
                                raise ValueError(f"{role} final output differs from captured Head input")
''' + marker.replace('{ "file"', '{ "block":6, "file"'))
    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bridge, output / "pocketvoice-agentio-ascend-resource-rerun.py")
    (output / "strict-tail.cc").write_text(runner, encoding="utf-8")
    (output / "capture_tail_device.py").write_text(driver, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("bridge", type=Path, help="Archived pocketvoice-agentio-ascend-resource-rerun.py")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.archive, args.bridge, args.output)
