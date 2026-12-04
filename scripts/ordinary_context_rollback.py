"""Back up or restore the verified daily SenseVoice context, using the app UID."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import secrets
import shlex
import subprocess
import sys

from verify_ordinary_model_state import PRIVATE_CONTEXT, identity, private
from verify_ordinary_readiness import PACKAGE, SHA256, adb_shell, inspect_device, read_json, require


DAILY = "02264360b7bcf94c9af5bc39b7df99138b77e2640dd14ca58dc412bd98f92c18"
ONYX = "10.144.0.2:5555"


def require_daily(adb, serial, shell, rehearsal):
    if rehearsal:
        name = subprocess.run([adb, "-s", serial, "emu", "avd", "name"], check=True,
                              capture_output=True, text=True, timeout=10).stdout.splitlines()
        require(serial == "emulator-5586" and name[:1] == ["pv-ordinary-abi-audit"]
                and shell("getprop", "ro.kernel.qemu") == "1", "Expected the disposable rollback emulator")
        path = shell("pm", "path", PACKAGE).removeprefix("package:")
        require(path.startswith("/data/app/") and path.endswith("/base.apk")
                and identity(shell("sha256sum", path), path) == DAILY, "Expected the exact daily APK")
    else:
        require(serial == ONYX and inspect_device(shell, None, DAILY, "onyx")["status"] == "daily_installed",
                "Expected the exact daily APK on the EasyTier Redmi")
    require(shell(f"if pidof {PACKAGE} >/dev/null; then echo running; else echo stopped; fi") == "stopped",
            "Stop the daily PocketVoice app before handling its model context")


def expected_context(receipt, serial):
    context = receipt["private_context"]
    require(receipt["endpoint"] == serial and receipt["installed_sha256"] == DAILY
            and type(context["bytes"]) is int and context["bytes"] > 0
            and isinstance(context["sha256"], str) and SHA256.fullmatch(context["sha256"]),
            "Receipt does not bind the daily context for this target")
    return context


def verify_file(stream, context):
    size = stream.seek(0, 2)
    stream.seek(0)
    require(size == context["bytes"] and file_digest(stream, "sha256").hexdigest() == context["sha256"],
            "Context backup differs from the preflight identity")
    stream.seek(0)


def transfer(adb, serial, action, receipt, backup, rehearsal=False):
    context = expected_context(receipt, serial)
    shell = adb_shell(adb, serial) if not rehearsal else lambda *args: subprocess.run(
        [adb, "-s", serial, "shell", *args], check=True, capture_output=True, text=True, timeout=12).stdout.strip()
    require_daily(adb, serial, shell, rehearsal)
    if action == "backup":
        with backup.open("x+b") as output:
            try:
                subprocess.run([adb, "-s", serial, "exec-out", "run-as", PACKAGE, "cat", PRIVATE_CONTEXT],
                               stdout=output, check=True, timeout=600)
                verify_file(output, context)
            except BaseException:
                output.close()
                backup.unlink()
                raise
    else:
        with backup.open("rb") as source:
            verify_file(source, context)
            # Stage within the app directory so publication is a same-filesystem rename.
            command = (f"set -eu; umask 077; target={PRIVATE_CONTEXT}; "
                       'test ! -L "$target"; test ! -e "$target" || test -f "$target"; '
                       'part=$(mktemp "$target.rollback.XXXXXX"); '
                       """trap 'rm -f "$part"' EXIT; trap 'exit 1' HUP INT TERM; cat > "$part"; """
                       f'test "$(stat -c %s "$part")" = {context["bytes"]}; '
                       f'sum=$(sha256sum "$part" | cut -d " " -f 1); test "$sum" = {context["sha256"]}; '
                       f'if pidof {PACKAGE} >/dev/null; then exit 1; fi; '
                       'sync -f "$part" || sync; mv -f "$part" "$target"; sync -f "$target" || sync')
            remote = f"run-as {PACKAGE} sh -c {shlex.quote(command)}"
            if rehearsal:
                subprocess.run([adb, "-s", serial, "shell", "-T", remote],
                               stdin=source, check=True, timeout=600)
            else:
                stage_path = (f"/sdcard/Android/data/{PACKAGE}/files/"
                              f".pv-context-rollback-{secrets.token_hex(8)}.bin")
                shell(f"test ! -e {stage_path}")
                try:
                    subprocess.run([adb, "-s", serial, "push", str(backup), stage_path],
                                   check=True, timeout=600, capture_output=True)
                    require(identity(shell("sha256sum", stage_path), stage_path) == context["sha256"],
                            "Device-side temporary context differs from the backup")
                    # The outer Android shell can read the pushed file. run-as handles only its private output.
                    subprocess.run([adb, "-s", serial, "shell", f"cat {stage_path} | {remote}"],
                                   check=True, timeout=120, capture_output=True)
                finally:
                    shell(f"rm -f {stage_path}; test ! -e {stage_path}")
        require(identity(private(shell, f"sha256sum {PRIVATE_CONTEXT}"), PRIVATE_CONTEXT) == context["sha256"],
                "Published context differs from the preflight identity")
    require_daily(adb, serial, shell, rehearsal)
    return dict(action=action, endpoint=serial, installed_sha256=DAILY, context=context, rehearsal=rehearsal)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"))
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--adb", default="adb")
    args = parser.parse_args()
    try:
        print(json.dumps(transfer(args.adb, args.serial, args.action, read_json(args.receipt), args.backup)))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Context {args.action} failed: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
