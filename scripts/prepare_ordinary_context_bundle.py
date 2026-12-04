"""Prepare a device-bound diagnostic SenseVoice import ZIP from a verified context run."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import shutil
from zipfile import ZIP_STORED, ZipFile

from verify_ordinary_readiness import require


BASE_FILES = {"sensevoice/libmodel.so", "sensevoice/tokens.txt", "sensevoice/info.txt", "sensevoice/LICENSE.txt"}
CONTEXT_MEMBER = "sensevoice/model.bin"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def prepare(base, model_receipt, context, lineage, output):
    require(digest(base) == model_receipt["archive_sha256"], "Frozen model import archive changed")
    generated = lineage["generated_context"]
    cold = lineage["observations"]["candidate-cold-generate"]
    warm = lineage["observations"]["candidate-generated-context"]
    require(lineage["scratch_removed"] and lineage["daily_apk_before"] == lineage["daily_apk_after"]
            and all(arm["exit_code"] == 0 and arm["backend"] == "sensevoice_qnn" and arm["nonempty"]
                    for arm in (cold, warm))
            and cold["text_sha256"] == warm["text_sha256"],
            "The native fixture does not support a candidate context comparison")
    require(context.stat().st_size == generated["bytes"] and digest(context) == generated["sha256"],
            "Generated context differs from the verified context run")
    require(all(lineage["verified_components"].get("model/" + name) == model_receipt["files"]["sensevoice/" + name]["sha256"]
                for name in ("libmodel.so", "tokens.txt")), "The context was generated with different model assets")

    with ZipFile(base) as source:
        require(len(source.namelist()) == len(BASE_FILES) and set(source.namelist()) == BASE_FILES,
                "Unexpected base SenseVoice members")
        with ZipFile(output, "x", compression=ZIP_STORED) as target:
            for name in sorted(BASE_FILES):
                with source.open(name) as reader, target.open(name, "w") as writer:
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
            with context.open("rb") as reader, target.open(CONTEXT_MEMBER, "w") as writer:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
    with ZipFile(output) as result:
        for name in BASE_FILES:
            with result.open(name) as readback:
                require(file_digest(readback, "sha256").hexdigest() == model_receipt["files"][name]["sha256"],
                        f"Repacked model member differs: {name}")
        with result.open(CONTEXT_MEMBER) as readback:
            require(file_digest(readback, "sha256").hexdigest() == generated["sha256"], "Repacked context differs")
    return dict(scope="onyx device-bound diagnostic; separate from the frozen ordinary model archive",
                archive=output.name, archive_sha256=digest(output), base_archive_sha256=model_receipt["archive_sha256"],
                candidate_apk_sha256=lineage["known_candidate_sha256"], firmware=lineage["firmware"],
                model_sha256=model_receipt["files"]["sensevoice/libmodel.so"]["sha256"],
                context_sha256=generated["sha256"], context_bytes=generated["bytes"],
                verified_fixture_text_sha256=warm["text_sha256"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "model-receipt", "context", "lineage", "out", "receipt"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    result = prepare(args.base, json.loads(args.model_receipt.read_bytes()), args.context,
                     json.loads(args.lineage.read_bytes()), args.out)
    with args.receipt.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
