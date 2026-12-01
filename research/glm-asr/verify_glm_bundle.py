"""Verify the deployed GLM runtime and selected graph bundle before inference."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qwen3-ar1"))
from replay_frozen import run_shell, verify_files


def checked_hashes(rows):
    result = {}
    for filename, digest in rows:
        path = PurePosixPath(filename)
        if (path.is_absolute() or not path.parts or ".." in path.parts or "\\" in filename
                or path.as_posix() != filename or filename in result or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError(f"Invalid or duplicate frozen asset: {filename}")
        result[filename] = digest
    if not result:
        raise ValueError("Empty asset group")
    return result


def asset_groups(manifest, shared):
    runtime = checked_hashes(manifest["runtime"].items())
    model = [*manifest["assets"].values()]
    for graph, record in manifest["graphs"].items():
        if not shared or not graph.startswith(("glm_decoder_", "glm_head_")):
            model.append(record)
    bundle = checked_hashes((record["path"], record["sha256"]) for record in model)
    if len(runtime) != 5 or len(bundle) != (21 if shared else 29):
        raise ValueError("Incorrect runtime or graph inventory coverage")
    groups = {"runtime": runtime, "bundle": bundle}
    if shared:
        matrix = manifest["shared_bundle"]
        contexts = matrix["contexts"]
        if (matrix["slots"] != manifest["llama"]["slots"] or matrix["decode_widths"] != [1, 4]
                or set(contexts) != {*(f"{i:02d}" for i in range(7)), "head"}):
            raise ValueError("Incorrect shared graph bundle coverage")
        groups["shared"] = checked_hashes((entry["deployment_path"], entry["sha256"])
                                          for entry in contexts.values())
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--device", required=True, help="EasyTier ADB endpoint")
    parser.add_argument("--runtime", required=True, help="remote runtime directory")
    parser.add_argument("--bundle", required=True, help="remote native bundle directory")
    parser.add_argument("--shared", help="remote shared Decoder and Head directory, when enabled")
    args = parser.parse_args()
    raw = args.manifest.read_bytes()
    manifest = json.loads(raw)
    if manifest["schema_version"] != 1:
        raise ValueError("Unsupported GLM manifest schema")
    groups = asset_groups(manifest, bool(args.shared))
    adb = ["adb", "-s", args.device]
    phone, _ = run_shell(adb, ["getprop", "ro.product.device"])
    soc, _ = run_shell(adb, ["getprop", "ro.soc.model"])
    if (phone.strip(), soc.strip()) != ("onyx", manifest["device"]["soc"]):
        raise ValueError("Unexpected GLM validation device")
    firmware, _ = run_shell(adb, ["getprop", "ro.build.fingerprint"])
    counts = {}
    for group, expected in groups.items():
        verify_files(adb, getattr(args, group), expected)
        counts[group] = len(expected)
    result = dict(manifest_sha256=hashlib.sha256(raw).hexdigest(),
                  model=manifest["model"], model_revision=manifest["modelscope_revision"],
                  layout="shared" if args.shared else "native", target=manifest["device"],
                  android_build_fingerprint=firmware.strip(), verified=counts)
    with args.receipt.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
