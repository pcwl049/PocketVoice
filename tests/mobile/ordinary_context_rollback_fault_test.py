"""Exercise physical staging and cleanup on a fake ADB link."""

from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from ordinary_context_rollback import DAILY, ONYX, PACKAGE, PRIVATE_CONTEXT, restore_lock, transfer


class RollbackStageTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.backup = self.root / "known-context.bin"
        self.payload = b"known daily context"
        self.backup.write_bytes(self.payload)
        self.context = dict(bytes=len(self.payload), sha256=sha256(self.payload).hexdigest())
        self.files = {}
        self.directories = {}
        self.private = b"existing context"
        self.boot = "00000000-0000-0000-0000-000000000001"
        self.fail_cleanup = False
        self.fail_publish = None
        self.pushes = 0
        self.partial_push = False
        self.change_boot_after_push = False
        self.apk = "/data/app/PocketVoice/base.apk"

    def shell(self, command, *args):
        if command == "getprop":
            return {"ro.product.device": "onyx", "ro.product.cpu.abi": "arm64-v8a", "ro.kernel.qemu": ""}[args[0]]
        if command == "pm":
            return f"package:{self.apk}" if args[0] == "path" else f"package:{PACKAGE}"
        if command.startswith("if pidof"):
            return "stopped"
        if command.startswith("run-as"):
            return f"{sha256(self.private).hexdigest()}  {PRIVATE_CONTEXT}"
        if command == "cat":
            return self.boot
        if command == "sha256sum":
            path, = args
            self.assertEqual(path, self.apk)
            return f"{DAILY}  {path}"
        self.assertTrue(command.startswith("set -eu;"))
        expected_boot, = re.findall(r'boot_id\)" = ([0-9a-f-]+);', command)
        if self.boot != expected_boot:
            raise subprocess.CalledProcessError(1, "boot guard")
        if "mkdir " in command:
            directory, token = re.search(r"mkdir ([^;]+); printf '%s' ([0-9a-f]+)", command).groups()
            self.assertNotIn(directory, self.directories)
            self.directories[directory] = token
            return ""
        owner = re.search(r'cat ([^ ]+)/owner\)" = ([0-9a-f]+);', command)
        if owner:
            directory, token = owner.groups()
            if self.directories.get(directory) != token:
                raise subprocess.CalledProcessError(1, "stage owner")
        if "rmdir" in command:
            if self.fail_cleanup:
                raise subprocess.CalledProcessError(1, "cleanup")
            self.files.pop(directory + "/context.bin", None)
            self.directories.pop(directory, None)
            return ""
        if "| run-as" in command:
            if self.fail_publish != "before":
                self.private = self.files[directory + "/context.bin"]
            if self.fail_publish:
                raise subprocess.CalledProcessError(1, "publish")
            return ""
        if owner:
            path = directory + "/context.bin"
            return f"{sha256(self.files[path]).hexdigest()}  {path}"
        self.assertIn("test ! -L", command)
        return ""

    def adb(self, args, **_):
        if args[1:] == ["devices", "-l"]:
            return subprocess.CompletedProcess(args, 0, f"{ONYX}\tdevice product:onyx transport_id:17\n")
        if args[3] == "push":
            self.assertEqual(args[1:3], ["-t", "17"])
            self.pushes += 1
            _, _, _, _, source, destination = args
            data = Path(source).read_bytes()
            self.files[destination] = data[:1] if self.partial_push else data
            if self.change_boot_after_push:
                self.boot = "00000000-0000-0000-0000-000000000002"
        else:
            self.assertEqual(args[3], "shell")
            if args[4].startswith("set -eu;"):
                self.assertEqual(args[1:3], ["-t", "17"])
            return subprocess.CompletedProcess(args, 0, self.shell(*args[4:]))

    def restore(self):
        with patch("ordinary_context_rollback.subprocess.run", side_effect=self.adb):
            receipt = dict(endpoint=ONYX, installed_sha256=DAILY, private_context=self.context)
            return transfer("adb", ONYX, "restore", receipt, self.backup)

    def test_disconnect_retains_attempt_and_retry_removes_only_its_stage(self):
        for point in ("before", "after"):
            with self.subTest(point=point):
                self.private = b"existing context"
                self.fail_publish, self.fail_cleanup = point, True
                with self.assertRaises(subprocess.CalledProcessError) as raised:
                    self.restore()
                self.assertEqual(raised.exception.cmd, "publish")
                self.assertIn("cleanup is pending", raised.exception.__notes__[0])
                self.assertEqual(self.private, b"existing context" if point == "before" else self.payload)
                self.assertEqual(len(self.files), 1)
                self.assertTrue((self.root / "known-context.bin.restore-stage.json").is_file())
                self.files["unrelated-file"] = b"keep"
                self.fail_publish, self.fail_cleanup = None, False
                self.restore()
                self.assertEqual(self.private, self.payload)
                self.assertEqual(self.files, {"unrelated-file": b"keep"})
                self.assertEqual(list(self.root.iterdir()), [self.backup])
                self.files.clear()

    def test_boot_change_preserves_recorded_staging_file(self):
        self.fail_publish, self.fail_cleanup = "before", True
        with self.assertRaises(subprocess.CalledProcessError):
            self.restore()
        older_files = self.files.copy()
        self.boot = "00000000-0000-0000-0000-000000000002"
        with self.assertRaisesRegex(ValueError, "different device boot"):
            self.restore()
        self.assertEqual(self.files, older_files)
        self.assertEqual(self.pushes, 1)

    def test_cleanup_error_after_success_retains_only_the_known_stage(self):
        self.fail_cleanup = True
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.restore()
        self.assertEqual(raised.exception.cmd, "cleanup")
        self.assertEqual(self.private, self.payload)
        self.assertIn("cleanup is pending", raised.exception.__notes__[0])
        self.fail_cleanup = False
        self.restore()
        self.assertFalse(self.files)
        self.assertEqual(list(self.root.iterdir()), [self.backup])

    def test_another_active_restore_prevents_a_second_upload(self):
        entered, release = Event(), Event()

        def hold():
            with restore_lock():
                entered.set()
                release.wait()

        thread = Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(entered.wait(3))
            with self.assertRaises((BlockingIOError, ValueError)):
                self.restore()
        finally:
            release.set()
            thread.join()
        self.assertEqual(self.pushes, 0)

    def test_partial_upload_never_reaches_private_publication(self):
        self.partial_push = True
        with self.assertRaisesRegex(ValueError, "differs from the backup"):
            self.restore()
        self.assertEqual(self.private, b"existing context")
        self.assertFalse(self.files)
        self.assertFalse(self.directories)

    def test_mid_attempt_reboot_refuses_write_and_cleanup_on_new_boot(self):
        self.change_boot_after_push = True
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.restore()
        self.assertEqual(raised.exception.cmd, "boot guard")
        self.assertEqual(self.private, b"existing context")
        self.assertTrue(self.files)


if __name__ == "__main__":
    unittest.main()
