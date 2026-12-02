"""Create a portable manifest for the selected GLM-ASR SM8735 graph bundle."""
import argparse
import hashlib
import json
from pathlib import Path
import re

REVISION = "d17ac1a44329454bbb989fe0c1a4ef88eb028689"


def file_entry(root, path):
    path = path.resolve(strict=True)
    relative = path.relative_to(root)
    with path.open("rb") as data:
        digest = hashlib.file_digest(data, "sha256").hexdigest()
    return dict(path=relative.as_posix(), bytes=path.stat().st_size, sha256=digest)


def runtime_files(sdk):
    """Use the same QAIRT runtime identity as the frozen Qwen bundle."""
    baseline_path = Path(__file__).resolve().parents[1] / "qwen3-ar1" / "baseline-manifest.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    root = sdk.resolve(strict=True)
    result = {}
    for name, expected in baseline["runtime"].items():
        directory = "hexagon-v73/unsigned" if name == "libQnnHtpV73Skel.so" else "aarch64-android"
        entry = file_entry(root, root / "lib" / directory / name)
        if entry["sha256"] != expected:
            raise ValueError(f"QAIRT library differs from the frozen Qwen runtime: {name}")
        result[name] = entry["sha256"]
    return result


def shared_contexts(directory):
    root = directory.resolve(strict=True)
    receipt = json.loads((root / "matrix.json").read_text(encoding="utf-8"))
    graphs = {f"{i:02d}": {f"glm_decoder_{i:02d}_128": 21, f"glm_decoder_{i:02d}_ar4": 21} for i in range(7)}
    graphs["head"] = {"glm_head_ar1": 2, "glm_head_ar4": 2}
    if set(receipt) != set(graphs):
        raise ValueError("Unexpected shared Context matrix coverage")
    entries = {}
    for block, ports in graphs.items():
        row = receipt[block]
        filename = f"shared-block-{block}.bin"
        entry = file_entry(root, root / block / filename)
        if (row["ports"] != ports or row["metadata_exact"] is not True
                or entry["sha256"] != row["sha256"] or entry["bytes"] != row["shared_bytes"]):
            raise ValueError(f"Shared Context differs from its ABI or asset receipt: {block}")
        entries[block] = dict(entry, deployment_path=filename, ports=ports)
    return dict(slots=128, decode_widths=[1, 4], contexts=entries)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--slots", type=int, choices=(128, 256), default=128)
    parser.add_argument("--decoder-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, help="pin the reference tokenizer and prompt assets")
    parser.add_argument("--verifier-receipts", type=Path, help="directory containing ar2/4/8 context receipts")
    parser.add_argument("--qairt-sdk", type=Path, help="check and pin the shipped Android QAIRT runtime")
    parser.add_argument("--shared-matrix", type=Path, help="check and pin the AR1/AR4 shared Context files")
    parser.add_argument("--decoder-calibration-audit", type=Path, help="pin the native Decoder source audit")
    args = parser.parse_args()
    if args.slots == 256 and (args.verifier_receipts or args.shared_matrix or args.decoder_calibration_audit):
        parser.error("The existing verifier, shared Context and calibration audit formats apply to 128 slots")
    root = args.bundle.resolve(strict=True)
    decoder = args.decoder_dir.resolve(strict=True)
    graph = "layer0_w8a16.bin"
    names = [
        "glm_encoder_frontend",
        *(f"glm_encoder_{i:02d}_{i+1:02d}" for i in range(0, 32, 2)),
        "glm_projector",
        *(f"glm_decoder_{block:02d}_{args.slots}" for block in range(7)),
        "glm_head_ar1",
    ]
    manifest = {
        "schema_version": 1,
        "model": "zai-org/GLM-ASR-Nano-2512",
        "modelscope_revision": REVISION,
        "weights_sha256": "b8af83ccf6b34dfc7921cedcc46d4a6dc6aaffa661b8f71b44e3a2ff60a90a91",
        "device": {"architecture": "v73", "soc": "SM8735", "qairt": "2.52.1.261105"},
        "inputs": {"sample_rate": 16000, "mel_bins": 128, "mel_frames": 3000},
        "llama": {"layers": 28, "hidden_width": 2048, "kv_heads": 4, "head_dim": 128,
                  "slots": args.slots, "prefill_width": 1, "decode_width": 1,
                  "audio_token": 59260, "eos_ids": [59246, 59253, 59255], "vocabulary": 59264},
        "quantization": {"graph": "W8A16", "kv": "U16 tensor scale/offset",
                         "decoder_calibration": "complete prompt and initial decode positions" if args.slots == 128
                         else "sampled long-prompt positions including the 128-slot boundary"},
        "assets": {name: file_entry(root, root / name)
                   for name in ("embedding.fp16", "norm.f32", "rope.f32")},
        "graphs": {name: file_entry(root, (decoder if name.startswith("glm_decoder_") else root) / name / graph)
                   for name in names},
    }
    if manifest["assets"]["rope.f32"]["bytes"] != args.slots * 2 * manifest["llama"]["head_dim"] * 4:
        raise ValueError("RoPE table size does not match the selected context slots")
    if args.checkpoint:
        checkpoint = args.checkpoint.resolve(strict=True)
        if (checkpoint / "REVISION.txt").read_text(encoding="utf-8").strip() != REVISION:
            raise ValueError("Reference checkpoint revision differs from the GLM bundle")
        manifest["reference_assets"] = {
            name: file_entry(checkpoint, checkpoint / name)
            for name in ("tokenizer.json", "tokenizer_config.json", "chat_template.jinja",
                         "processor_config.json", "generation_config.json")
        }
    if args.verifier_receipts:
        manifest["verifier_bundles"] = {}
        for width in (2, 4, 8):
            flavor = f"ar{width}"
            rows = json.loads((args.verifier_receipts / flavor / "contexts.json").read_text(encoding="utf-8"))
            expected = {f"glm_decoder_{block:02d}_{flavor}" for block in range(7)} | {f"glm_head_{flavor}"}
            if set(rows) != expected or any(
                not isinstance(row, list) or len(row) != 2
                or not isinstance(row[1], str) or not re.fullmatch(r"[a-f0-9]{64}", row[1])
                for row in rows.values()
            ):
                raise ValueError(f"Incomplete {flavor} context receipt")
            manifest["verifier_bundles"][flavor] = {
                "decode_width": width, "slots": 128,
                "graphs": {name: dict(path=f"{name}/{graph}", sha256=row[1]) for name, row in rows.items()},
            }
    if args.qairt_sdk:
        manifest["runtime"] = runtime_files(args.qairt_sdk)
    if args.shared_matrix:
        manifest["shared_bundle"] = shared_contexts(args.shared_matrix)
    if args.decoder_calibration_audit:
        audit_file = args.decoder_calibration_audit.resolve(strict=True)
        audit = json.loads(audit_file.read_text(encoding="utf-8"))
        if (audit["no_overlap"] is not True or set(audit["blocks"]) != set(map(str, range(7)))
                or any(not row["calibration"] or not row["validation"] for row in audit["blocks"].values())):
            raise ValueError("Incomplete native Decoder calibration audit")
        manifest["decoder_calibration_audit"] = {
            **file_entry(audit_file.parent, audit_file), "sources": audit["blocks"],
        }
    args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Recorded {len(names)} contexts and {len(manifest['assets'])} host tensors")


if __name__ == "__main__":
    main()
