"""Validate frozen PocketVoice assets and score independent evaluation runs."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile

import pv_next_decisions
import pv_next_eval
import pv_next_run


def validate(manifest_path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if manifest["schema_version"] != 1 or not manifest["assets"]:
        raise ValueError("Expected a version 1 manifest with frozen assets")
    for name, asset in manifest["assets"].items():
        expected = asset["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError(f"{name}: invalid SHA-256")
        source = manifest_path.parent / asset["path"]
        try:
            if "member" in asset:
                with ZipFile(source) as archive, archive.open(asset["member"]) as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
            else:
                with source.open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
        except (OSError, KeyError) as error:
            raise ValueError(f"{name}: {error}") from error
        if actual != expected:
            raise ValueError(f"{name}: SHA-256 mismatch ({actual})")
    return {"verified": list(manifest["assets"]), "baseline_ids": list(manifest["baselines"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate_command = commands.add_parser("validate")
    validate_command.add_argument("--manifest", type=Path, required=True)
    pv_next_eval.add_commands(commands)
    pv_next_decisions.add_commands(commands)
    pv_next_run.add_arguments(commands.add_parser("run"))
    args = parser.parse_args()
    if args.command == "run":
        return pv_next_run.run_from_args(args)
    args.task = args.command
    try:
        if args.task == "validate":
            result = validate(args.manifest)
        elif args.task in ("make-splits", "score"):
            result = pv_next_eval.evaluate(args)
        else:
            result = pv_next_decisions.evaluate(args)
    except (OSError, KeyError, OverflowError, TypeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
