"""Rehearse exact same-package rollback with synthetic context on a disposable AVD."""

from hashlib import file_digest, sha256
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time
from unittest.mock import patch

from ordinary_context_rollback import DAILY, PACKAGE, PRIVATE_CONTEXT, require_daily, transfer
from verify_ordinary_readiness import require


SERIAL = "emulator-5586"
CANDIDATE = "f10bb3f20dbef12bcdddfc378abf3da0d109068f3434bb8d248f6ed679f4fedd"


def adb(*args, timeout=20):
    return subprocess.run(["adb", "-s", SERIAL, *args], check=True, capture_output=True, timeout=timeout).stdout


def app_shell(command):
    return adb("shell", f"run-as {PACKAGE} sh -c {shlex.quote(command)}").decode().strip()


def metadata():
    return app_shell(f"stat -c '%u:%g %a' {PRIVATE_CONTEXT}; ls -Z {PRIVATE_CONTEXT}")


def staged_restore_fixture(backup, context):
    external = f"/sdcard/Android/data/{PACKAGE}/files"
    marker = f"{external}/keep-staged-transport-fixture"
    adb("shell", f"set -eu; mkdir -p {external}; printf keep > {marker}")
    app_shell(f"umask 077; printf before-staged-restore > {PRIVATE_CONTEXT}")
    original_metadata = metadata()
    receipt = dict(endpoint=SERIAL, installed_sha256=DAILY, private_context=context)
    run = subprocess.run

    def guard(adb_name, serial, shell, _physical):
        require_daily(adb_name, serial, shell, rehearsal=True)

    def emulator_shell_factory(adb_name, serial):
        require(adb_name == "adb" and serial == SERIAL, "Expected the disposable rollback emulator")
        return lambda *args: adb("shell", *args).decode().strip()

    for after_publication in (False, True):
        app_shell(f"printf before-staged-restore > {PRIVATE_CONTEXT}")

        def interrupt(args, **kwargs):
            if args[1] == "-t" and args[3] == "shell":
                command = args[4]
                if " | run-as " in command:
                    if after_publication:
                        run(args, **kwargs)
                    raise subprocess.CalledProcessError(1, "simulated-publish-disconnect")
                if "rmdir" in command:
                    raise subprocess.CalledProcessError(1, "simulated-cleanup-disconnect")
            return run(args, **kwargs)

        with (patch("ordinary_context_rollback.require_daily", side_effect=guard),
              patch("ordinary_context_rollback.adb_shell", side_effect=emulator_shell_factory)):
            with patch("ordinary_context_rollback.subprocess.run", side_effect=interrupt):
                try:
                    transfer("adb", SERIAL, "restore", receipt, backup)
                except subprocess.CalledProcessError as error:
                    require(error.cmd == "simulated-publish-disconnect"
                            and "cleanup is pending" in " ".join(getattr(error, "__notes__", ())),
                            "Restore lost the primary transport error")
                else:
                    raise RuntimeError("Simulated transport break was not observed")
            journal = backup.with_name(backup.name + ".restore-stage.json")
            token = json.loads(journal.read_bytes())["token"]
            path = f"{external}/.pv-context-rollback-{token}"
            require(adb("shell", "cat", path + "/owner").decode().strip() == token,
                    "Journal does not name the actual Android stage")
            before_retry = adb("exec-out", "run-as", PACKAGE, "cat", PRIVATE_CONTEXT)
            expected = backup.read_bytes()
            require(before_retry == (expected if after_publication else b"before-staged-restore"),
                    "Simulated disconnect left an unexpected private model")
            transfer("adb", SERIAL, "restore", receipt, backup)
        adb("shell", f'test ! -e {path}; test -z "$(find {external} -maxdepth 1 -name \'.pv-context-rollback-*\' -print -quit)"')
        require(not journal.exists() and adb("shell", "cat", marker).strip() == b"keep"
                and adb("exec-out", "run-as", PACKAGE, "cat", PRIVATE_CONTEXT) == expected
                and metadata() == original_metadata,
                "Retry did not restore the exact file or changed unrelated data")
    return dict(scope="real Android emulator ADB transfer and filesystem; injected host-side disconnect",
                recovery_after_pre_publish_error=True, recovery_after_post_publish_error=True,
                primary_error_preserved=True, external_marker_retained=True, final_private_metadata=metadata())


def main(out, daily, candidate):
    for path, expected in ((daily, DAILY), (candidate, CANDIDATE)):
        with path.open("rb") as stream:
            require(file_digest(stream, "sha256").hexdigest() == expected, "APK identity changed")
    out.mkdir()
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        try:
            if adb("shell", "getprop", "sys.boot_completed", timeout=4).strip() == b"1":
                break
        except subprocess.SubprocessError:
            pass
        time.sleep(3)
    else:
        raise RuntimeError("Disposable emulator did not boot")
    require(adb("emu", "avd", "name").splitlines()[:1] == [b"pv-ordinary-abi-audit"]
            and adb("shell", "getprop", "ro.kernel.qemu").strip() == b"1", "Wrong emulator")
    require(f"package:{PACKAGE}".encode() not in adb("shell", "pm", "list", "packages", PACKAGE).splitlines(),
            "Expected a fresh disposable Android user")
    adb("install", str(daily), timeout=100)
    binary = bytes(range(256)) * 8192 + b"\0\n\r\nend"
    adb("shell", f"run-as {PACKAGE} sh -c 'umask 077; mkdir -p files/sensevoice; touch files/sensevoice/keep-marker'")
    command = f"umask 077; cat > {PRIVATE_CONTEXT}"
    subprocess.run(["adb", "-s", SERIAL, "shell", "-T", f"run-as {PACKAGE} sh -c {shlex.quote(command)}"],
                   input=binary, check=True, timeout=30)
    before = metadata()
    receipt = dict(endpoint=SERIAL, installed_sha256=DAILY,
                   private_context=dict(bytes=len(binary), sha256=sha256(binary).hexdigest()))
    backup = out / "synthetic-model.bin"
    transfer("adb", SERIAL, "backup", receipt, backup, rehearsal=True)
    require(backup.read_bytes() == binary, "Backup changed binary bytes")

    # Simulate the first candidate's ARM64 model-preparation deletion on the x86_64 fixture.
    app_shell(f"rm {PRIVATE_CONTEXT}")
    adb("install", "-r", str(candidate), timeout=100)
    path = adb("shell", "pm", "path", PACKAGE).decode().strip().removeprefix("package:")
    require(adb("shell", "sha256sum", path).decode().split()[0] == CANDIDATE, "Unexpected candidate APK")
    try:
        transfer("adb", SERIAL, "restore", receipt, backup, rehearsal=True)
    except ValueError as error:
        require(str(error) == "Expected the exact daily APK", "Wrong candidate-phase failure")
    else:
        raise RuntimeError("Restore was allowed with the candidate still installed")

    adb("install", "-r", str(daily), timeout=100)
    corrupt = out / "wrong-model.bin"
    corrupt.write_bytes(bytes([binary[0] ^ 255]) + binary[1:])
    try:
        transfer("adb", SERIAL, "restore", receipt, corrupt, rehearsal=True)
    except ValueError as error:
        require(str(error) == "Context backup differs from the preflight identity", "Wrong corrupt-backup failure")
    else:
        raise RuntimeError("Restore accepted a corrupt backup")
    app_shell(f"test ! -e {PRIVATE_CONTEXT}")
    transfer("adb", SERIAL, "restore", receipt, backup, rehearsal=True)
    real_run = subprocess.run

    def alter_upload(command, **kwargs):
        if command[3:5] == ["shell", "-T"]:
            del kwargs["stdin"]
            kwargs["input"] = altered
        return real_run(command, **kwargs)

    for altered in (binary[:100], corrupt.read_bytes()):
        with patch("ordinary_context_rollback.subprocess.run", side_effect=alter_upload):
            try:
                transfer("adb", SERIAL, "restore", receipt, backup, rehearsal=True)
            except subprocess.CalledProcessError:
                pass
            else:
                raise RuntimeError("Restore accepted a damaged ADB upload")
        require(adb("exec-out", "run-as", PACKAGE, "cat", PRIVATE_CONTEXT) == binary,
                "A damaged restore replaced the existing context")
        app_shell('test ! -e "$(find files/sensevoice -name \'model.bin.rollback.*\' -print -quit)"')
    transfer("adb", SERIAL, "restore", receipt, backup, rehearsal=True)
    after = metadata()
    require(adb("exec-out", "run-as", PACKAGE, "cat", PRIVATE_CONTEXT) == binary and before == after,
            "Restoration changed bytes, owner, mode or SELinux label")
    app_shell("test -f files/sensevoice/keep-marker")
    result = dict(scope="exact APK replacement on x86_64 with simulated ARM64 context deletion",
                  daily_apk_sha256=DAILY, candidate_apk_sha256=CANDIDATE, context=receipt["private_context"],
                  backup_verified=True, refused_candidate_phase=True, refused_corruption=True,
                  refused_incomplete_upload=True, refused_same_size_corrupt_upload=True,
                  repeat_restore_verified=True, restored_metadata=after, model_marker_retained=True)
    result["staged_transport_fixture"] = staged_restore_fixture(backup, receipt["private_context"])
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main(*(Path(arg) for arg in sys.argv[1:]))
