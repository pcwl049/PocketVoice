"""Synthetic identity and process-outcome tests; no executable is run."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import pv_next_run as run


@unittest.skipUnless(run.os.name == "nt", "Windows host launcher")
class RunTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cfg, self.out = self.root / "frozen.json", self.root / "out"
        exe, wav = self.root / "trial.exe", self.root / "audio.wav"
        exe.write_bytes(b"synthetic exe bytes")
        wav.write_bytes(b"fixture")
        def spec(path):
            return {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        self.data = dict(schema=1, task="fixture", cwd=".", executable=spec(exe), assets={"audio": spec(wav)},
                         argv=["--audio path", {"asset": "audio"}], timeout_seconds=1)
        self.freeze()

    def freeze(self):
        self.cfg.write_text(json.dumps(self.data), encoding="utf-8")

    def invoke(self, **mode):
        return run.execute("fixture", self.cfg, self.out, **mode)

    @patch("pv_next_run.subprocess.Popen")
    def test_dry_run_pins_inputs_without_launch_or_writes(self, launch):
        before = sorted(self.root.iterdir())
        identity = self.invoke(dry_run=True)["identity"]
        self.assertEqual(identity["argv"], ["--audio path", str(self.root / "audio.wav")])
        self.assertEqual(identity["cwd"], str(self.root))
        self.assertEqual(sorted(self.root.iterdir()), before)
        launch.assert_not_called()
        (self.root / "audio.wav").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.invoke(dry_run=True)

    @patch("pv_next_run.subprocess.Popen")
    def test_digested_script_still_rejected_as_executable(self, launch):
        (self.root / "trial.exe").rename(self.root / "trial.cmd")
        self.data["executable"]["path"] = "trial.cmd"
        self.freeze()
        with self.assertRaisesRegex(ValueError, "explicit .exe"):
            self.invoke()
        launch.assert_not_called()

    @patch("pv_next_run.subprocess.Popen")
    def test_failure_retry_preserves_logs_success_never_repeats(self, launch):
        def child(argv, **options):
            self.assertEqual(argv[1:], ["--audio path", str(self.root / "audio.wav")])
            self.assertFalse(options["shell"])
            self.assertEqual(options["cwd"], str(self.root))
            self.assertNotIn("SECRET", options["env"])
            options["stdout"].write(b"observed stdout")
            options["stderr"].write(b"observed stderr")
            return launch.return_value
        launch.side_effect = child
        launch.return_value.wait.side_effect = [17, 0]
        self.assertEqual(self.invoke()["state"], "failed")
        initial = self.out / "attempt-1"
        before = (initial / "result.json").read_bytes()
        self.assertEqual((initial / "stdout.log").read_bytes(), b"observed stdout")
        self.assertEqual((initial / "stderr.log").read_bytes(), b"observed stderr")
        retry = self.invoke(resume=True)
        self.assertEqual((retry["state"], retry["attempt"]), ("succeeded", 2))
        self.assertEqual(self.invoke(resume=True), retry)
        self.assertEqual((initial / "result.json").read_bytes(), before)
        self.assertEqual(launch.call_count, 2)
        self.data["argv"].append("--changed")
        self.freeze()
        with self.assertRaisesRegex(ValueError, "identity differs"):
            self.invoke(resume=True)
        self.assertEqual(launch.call_count, 2)

    @patch("pv_next_run.subprocess.Popen")
    def test_missing_or_unknown_receipt_never_retries(self, launch):
        launch.return_value.wait.return_value = 7
        self.invoke()
        (self.out / "attempt-2").mkdir()
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.invoke(resume=True)
        launch.assert_called_once()
        path = self.out / "attempt-2" / "result.json"
        path.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unverified"):
            self.invoke(resume=True)
        launch.assert_called_once()

    @patch("pv_next_run.subprocess.Popen")
    def test_cancellation_requires_confirmed_stop_to_retry(self, launch):
        proc = launch.return_value
        proc.pid = 1234
        proc.wait.side_effect = [KeyboardInterrupt(), subprocess.TimeoutExpired("trial", 5)]
        self.assertEqual(self.invoke()["state"], "unconfirmed_stop")
        proc.kill.assert_called_once()
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.invoke(resume=True)
        launch.assert_called_once()

    @patch("pv_next_run.subprocess.Popen")
    def test_confirmed_timeout_can_be_retried_explicitly(self, launch):
        launch.return_value.wait.side_effect = [subprocess.TimeoutExpired("trial", 1), 1, 0]
        self.assertEqual(self.invoke()["state"], "timed_out")
        self.assertEqual(self.invoke(resume=True)["attempt"], 2)
        launch.return_value.kill.assert_called_once()


if __name__ == "__main__":
    unittest.main()
