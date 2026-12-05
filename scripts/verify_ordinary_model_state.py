"""Bind an onyx daily installation to the planned offline SenseVoice assets, read-only."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
import sys

from verify_ordinary_readiness import PACKAGE, SHA256, adb_shell, inspect_device, read_json, require


EXTERNAL = f"/sdcard/Android/data/{PACKAGE}/files/models/sensevoice"
PRIVATE_CONTEXT = "files/sensevoice/model.bin"
MODEL_FILES = ("libmodel.so", "tokens.txt")
POLICIES = ("auto", "standard", "fast", "mixed", "rescue", "firered", "firered_qnn", "zipformer_qnn")
PREFS = "shared_prefs/pocketvoice_prefs.xml"


def identity(output, path):
    fields = output.split()
    require(len(fields) == 2 and SHA256.fullmatch(fields[0]) and fields[1] == path,
            f"Unexpected checksum response for {path}")
    return fields[0]


def private(shell, command):
    return shell(f"run-as {PACKAGE} sh -c {shlex.quote(command)}")


def backend_policy(shell):
    # Send only allowlisted categories over ADB, without the rest of the preference file.
    pattern = '^[[:space:]]*<string name="backend_policy">{}</string>[[:space:]]*$'
    cases = " ".join(
        f"if grep -Eq {shlex.quote(pattern.format(mode))} "
        f"{PREFS}; then echo {mode}; exit 0; fi;" for mode in POLICIES)
    command = (f"if test ! -e {PREFS}; then echo absent; exit 0; fi; test -r {PREFS} || exit 1; "
               f"{cases} if grep -q 'name=\"backend_policy\"' {PREFS}; "
               "then echo unrecognized; else echo absent; fi")
    policy = private(shell, command)
    require(policy in (*POLICIES, "absent", "unrecognized"), "Unexpected preference probe response")
    return policy


def inspect(shell, index, receipt):
    require(index["model_import_archive"]["sha256"] == receipt["archive_sha256"]
            and receipt["backend"] == "sensevoice_qnn" and receipt["expected_import_root"] == "sensevoice",
            "Model receipt does not describe the selected offline model archive")
    candidate, daily = index["android_apk_sha256"], index["daily_android_rollback"]["sha256"]
    installed = inspect_device(shell, candidate, daily, "onyx")
    require(installed["status"] == "daily_installed", "Expected the daily APK on the physical onyx")
    policy = backend_policy(shell)
    model, private_model = {}, {}
    for leaf in MODEL_FILES:
        path = f"{EXTERNAL}/{leaf}"
        observed = shell(f"if test -f {path}; then sha256sum {path}; else echo absent; fi")
        model[leaf] = None if observed == "absent" else identity(observed, path)
        private_path = f"files/sensevoice/{leaf}"
        observed = private(shell, f"if test -f {private_path}; then sha256sum {private_path}; else echo absent; fi")
        private_model[leaf] = None if observed == "absent" else identity(observed, private_path)
    external_context = shell(f"if test -e {EXTERNAL}/model.bin; then echo present; else echo absent; fi")
    require(external_context in {"present", "absent"}, "Unexpected external context response")
    private_context = private(shell, f"if test -f {PRIVATE_CONTEXT}; then "
                                    f"stat -c %s {PRIVATE_CONTEXT} && sha256sum {PRIVATE_CONTEXT}; "
                                    f"elif test -e {PRIVATE_CONTEXT}; then echo invalid; else echo absent; fi")
    context = None
    if private_context != "absent":
        size, checksum = private_context.splitlines()
        require(size.isascii() and size.isdecimal() and int(size) > 0, "Invalid private model context size")
        context = dict(bytes=int(size), sha256=identity(checksum, PRIVATE_CONTEXT))
    require(inspect_device(shell, candidate, daily, "onyx") == installed, "Daily APK changed during preflight")
    return dict(**installed, backend_policy=policy,
                installed_external_sha256=model, model_import_sha256=receipt["archive_sha256"],
                installed_private_sha256=private_model,
                external_files_match=all(model[name] == receipt["files"][f"sensevoice/{name}"]["sha256"]
                                         for name in MODEL_FILES),
                private_files_differ=[name for name in MODEL_FILES if private_model[name] != model[name]],
                external_context_present=external_context == "present", private_context=context,
                sensevoice_start_can_remove_private_context=context is not None and external_context == "absent",
                service_started=False, device_modified=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--model-receipt", type=Path, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = dict(endpoint=args.serial, checked_utc=datetime.now(timezone.utc).isoformat(),
                      **inspect(adb_shell(args.adb, args.serial), read_json(args.index), read_json(args.model_receipt)))
        with args.out.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2)
            output.write("\n")
    except (OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
        parser.exit(1, f"Ordinary model state preflight failed: {error}\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
