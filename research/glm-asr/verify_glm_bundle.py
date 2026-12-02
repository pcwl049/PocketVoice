"""Verify the deployed GLM runtime and selected graph bundle before inference."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

from freeze_glm_bundle import runtime_files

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


def check_file(path, digest):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError(f"Local GLM asset differs from the frozen manifest: {path.name}")


def verify_local_group(root, expected):
    root = Path(root).resolve(strict=True)
    for name, digest in expected.items():
        path = (root / name).resolve(strict=True)
        if not path.is_relative_to(root):
            raise ValueError(f"Local GLM asset escapes its directory: {name}")
        check_file(path, digest)
    return len(expected)


def verify_local(args, manifest):
    groups = asset_groups(manifest, False)
    if runtime_files(Path(args.runtime)) != groups["runtime"]:
        raise ValueError("Local QAIRT SDK differs from the GLM manifest")
    counts = dict(runtime=len(groups["runtime"]), bundle=verify_local_group(args.bundle, groups["bundle"]))
    if args.shared:
        asset_groups(manifest, True)
        contexts = manifest["shared_bundle"]["contexts"]
        expected = checked_hashes((row["path"], row["sha256"]) for row in contexts.values())
        counts["shared"] = verify_local_group(args.shared, expected)
    if args.checkpoint:
        expected = checked_hashes((row["path"], row["sha256"]) for row in manifest["reference_assets"].values())
        if len(expected) != 5:
            raise ValueError("Incorrect reference asset coverage")
        revision = (args.checkpoint / "REVISION.txt").read_text(encoding="utf-8").strip()
        if revision != manifest["modelscope_revision"]:
            raise ValueError("Local checkpoint revision differs from the GLM manifest")
        counts["reference"] = verify_local_group(args.checkpoint, expected)
    if args.verifier_receipts:
        for width in (2, 4, 8):
            flavor = f"ar{width}"
            group = manifest["verifier_bundles"][flavor]
            names = {f"glm_decoder_{block:02d}_{flavor}" for block in range(7)} | {f"glm_head_{flavor}"}
            receipt = json.loads((args.verifier_receipts / flavor / "contexts.json").read_text(encoding="utf-8"))
            if (group["decode_width"] != width or group["slots"] != manifest["llama"]["slots"]
                    or set(group["graphs"]) != names or set(receipt) != names):
                raise ValueError(f"Incorrect {flavor} verifier inventory")
            checked_hashes((entry["path"], entry["sha256"]) for entry in group["graphs"].values())
            for name, record in group["graphs"].items():
                filename, digest = receipt[name]
                path = Path(filename)
                if not path.is_absolute() or digest != record["sha256"]:
                    raise ValueError(f"Source receipt differs from the manifest: {name}")
                check_file(path, digest)
            counts[flavor] = len(names)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("receipt", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--device", help="EasyTier ADB endpoint")
    mode.add_argument("--local", action="store_true", help="verify local build files without ADB")
    parser.add_argument("--runtime", required=True, help="remote runtime directory or local QAIRT SDK root")
    parser.add_argument("--bundle", required=True, help="native bundle directory")
    parser.add_argument("--shared", help="remote shared directory or local shared Context matrix")
    parser.add_argument("--checkpoint", type=Path, help="local reference tokenizer and prompt directory")
    parser.add_argument("--verifier-receipts", type=Path, help="local source receipts for AR2/4/8")
    args = parser.parse_args()
    raw = args.manifest.read_bytes()
    manifest = json.loads(raw)
    if manifest["schema_version"] != 1:
        raise ValueError("Unsupported GLM manifest schema")
    result = dict(manifest_sha256=hashlib.sha256(raw).hexdigest(),
                  model=manifest["model"], model_revision=manifest["modelscope_revision"],
                  target=manifest["device"])
    if args.local:
        result.update(scope="local file integrity", layout="native+shared" if args.shared else "native",
                      verified=verify_local(args, manifest))
    else:
        if args.checkpoint or args.verifier_receipts:
            parser.error("--checkpoint and --verifier-receipts require --local")
        groups = asset_groups(manifest, bool(args.shared))
        adb = ["adb", "-s", args.device]
        phone, _ = run_shell(adb, ["getprop", "ro.product.device"])
        soc, _ = run_shell(adb, ["getprop", "ro.soc.model"])
        if (phone.strip(), soc.strip()) != ("onyx", manifest["device"]["soc"]):
            raise ValueError("Unexpected GLM validation device")
        firmware, _ = run_shell(adb, ["getprop", "ro.build.fingerprint"])
        for group, expected in groups.items():
            verify_files(adb, getattr(args, group), expected)
        result.update(layout="shared" if args.shared else "native", android_build_fingerprint=firmware.strip(),
                      verified={group: len(expected) for group, expected in groups.items()})
    with args.receipt.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
