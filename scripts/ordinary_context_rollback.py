"""Back up or restore the verified daily SenseVoice context, using the app UID."""

import argparse
from contextlib import contextmanager
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import tempfile

from verify_ordinary_model_state import PRIVATE_CONTEXT, identity, private
from verify_ordinary_readiness import APK_PATH, PACKAGE, SHA256, adb_shell, inspect_device, read_json, require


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


@contextmanager
def restore_lock():
    if os.name != "nt":
        import fcntl

        path = Path(tempfile.gettempdir()) / f".pocketvoice-onyx-context-restore-{os.getuid()}.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as locked:
            fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, "Local\\PocketVoiceOnyxContextRestore")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        require(kernel.WaitForSingleObject(handle, 0) in {0, 128}, "Another onyx context restore is active")
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def restore_physical(adb, serial, backup, context, remote):
    backup = backup.resolve(strict=True)
    journal = backup.with_name(backup.name + ".restore-stage.json")
    with restore_lock():
        transports = subprocess.run([adb, "devices", "-l"], check=True, capture_output=True, text=True,
                                    timeout=12).stdout.splitlines()
        ids = [match[1] for line in transports
               if (match := re.fullmatch(rf"{re.escape(serial)}\s+device\s+.*\btransport_id:(\d+)\s*", line))]
        require(len(ids) == 1, "Expected a single active EasyTier ADB transport")
        target = [adb, "-t", ids[0]]

        def pinned(*args):
            return subprocess.run([*target, "shell", *args], check=True, capture_output=True, text=True,
                                  timeout=12).stdout.strip()

        require_daily(adb, serial, pinned, False)
        apk = pinned("pm", "path", PACKAGE).removeprefix("package:")
        require(APK_PATH.fullmatch(apk), "Expected one installed ordinary base APK")
        boot = pinned("cat", "/proc/sys/kernel/random/boot_id")
        require(re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", boot),
                "Missing Android boot identity for context restore")
        identity_fields = dict(endpoint=serial, boot_id=boot, apk_sha256=DAILY, context_sha256=context["sha256"])

        def stage_path(token):
            require(isinstance(token, str) and re.fullmatch(r"[a-f0-9]{16}", token),
                    "Invalid recorded context stage token")
            return f"/sdcard/Android/data/{PACKAGE}/files/.pv-context-rollback-{token}"

        guard = f'set -eu; test "$(cat /proc/sys/kernel/random/boot_id)" = {boot}; '

        def owner(path, token):
            return (f'test ! -L {path}; test -d {path}; test ! -L {path}/owner; '
                    f'test "$(cat {path}/owner)" = {token}; ')

        def remove_stage(path, token):
            pinned(guard + f"test ! -L {path}; if test -e {path}; then " + owner(path, token)
                   + f"rm -f {path}/context.bin {path}/owner; rmdir {path}; fi; test ! -e {path}")
            journal.unlink()

        require(not journal.is_symlink(), "Context stage journal must not be a symbolic link")
        if journal.exists():
            previous = read_json(journal)
            require(isinstance(previous, dict) and previous == dict(identity_fields, token=previous.get("token")),
                    f"Recorded stage belongs to a different device boot or context: {journal}")
            remove_stage(stage_path(previous["token"]), previous["token"])

        token = secrets.token_hex(8)
        stage = stage_path(token)
        pinned(guard + f"test ! -e {stage}; test ! -L {stage}")
        draft = journal.with_suffix(f".{token}.tmp")
        with draft.open("x", encoding="utf-8") as state:
            json.dump(dict(identity_fields, token=token), state)
            state.flush()
            os.fsync(state.fileno())
        draft.replace(journal)
        try:
            pinned(guard + f"mkdir {stage}; printf '%s' {token} > {stage}/owner")
            upload = stage + "/context.bin"
            subprocess.run([*target, "push", str(backup), upload],
                           check=True, timeout=600, capture_output=True)
            file_guard = f"test ! -L {upload}; test -f {upload}; "
            require(identity(pinned(guard + owner(stage, token) + file_guard + f"sha256sum {upload}"), upload)
                    == context["sha256"],
                    "Device-side temporary context differs from the backup")
            # The shell reads the staged file; run-as owns only the private output.
            apk_guard = (f'test "$(pm path {PACKAGE})" = package:{apk}; '
                         f'test "$(sha256sum {apk} | cut -d " " -f 1)" = {DAILY}; ')
            subprocess.run([*target, "shell", guard + apk_guard + owner(stage, token) + file_guard
                            + f"cat {upload} | {remote}"],
                           check=True, timeout=120, capture_output=True)
        except BaseException as error:
            try:
                remove_stage(stage, token)
            except (OSError, subprocess.SubprocessError, ValueError):
                error.add_note(f"Stage cleanup is pending. Retry after reconnecting to the same boot: {journal}")
            raise
        else:
            try:
                remove_stage(stage, token)
            except (OSError, subprocess.SubprocessError, ValueError) as error:
                error.add_note(f"Stage cleanup is pending. Retry after reconnecting to the same boot: {journal}")
                raise
        require_daily(adb, serial, pinned, False)
        require(pinned("cat", "/proc/sys/kernel/random/boot_id") == boot
                and identity(private(pinned, f"sha256sum {PRIVATE_CONTEXT}"), PRIVATE_CONTEXT) == context["sha256"],
                "Published context differs from the preflight identity or boot")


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
                restore_physical(adb, serial, backup, context, remote)
        if rehearsal:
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
        notes = "".join(note + "\n" for note in getattr(error, "__notes__", ()))
        parser.exit(1, f"Context {args.action} failed: {error}\n{notes}")


if __name__ == "__main__":
    sys.exit(main())
