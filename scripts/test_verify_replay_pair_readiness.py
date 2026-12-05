from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import verify_replay_pair_readiness as preflight


BOOT = "6aef44b3-1dc4-4d54-9c2b-a129125ff701"
INDEX = {"candidate_apk": {"sha256": "a" * 64}, "daily_rollback_apk": {"sha256": "b" * 64},
         "firmware": "fixture-firmware"}


class ReplayPairReadinessTests(unittest.TestCase):
    def test_locked_display_does_not_probe_foreground_activity(self):
        shell = Mock(side_effect=[BOOT, "fixture-firmware", "mScreenState=OFF", "deviceLocked=1", BOOT])
        with patch.object(preflight, "inspect_device", return_value={"status": "candidate_installed"}):
            report = preflight.physical_state(shell, INDEX)
        self.assertTrue(report["keyguard_locked"])
        self.assertFalse(report["ordinary_candidate_activity_visible"])
        self.assertEqual(shell.call_count, 5)

    def test_visible_activity_requires_the_bound_firmware_and_candidate(self):
        activity = "topResumedActivity=ActivityRecord{fixture com.stt.mobile/.MainActivity}"
        for installed, firmware, expected in (
            ("candidate_installed", "fixture-firmware", True),
            ("candidate_installed", "other-firmware", False),
            ("daily_installed", "fixture-firmware", False),
        ):
            with self.subTest(installed=installed, firmware=firmware):
                shell = Mock(side_effect=[BOOT, firmware, "mScreenState=ON", "deviceLocked=0", BOOT, activity])
                with patch.object(preflight, "inspect_device", return_value={"status": installed}):
                    report = preflight.physical_state(shell, INDEX)
                self.assertTrue(report["ordinary_activity_visible"])
                self.assertEqual(report["ordinary_candidate_activity_visible"], expected)

    def test_boot_change_during_snapshot_stops_preflight(self):
        shell = Mock(side_effect=[BOOT, "fixture-firmware", "mScreenState=ON", "deviceLocked=0", "other-boot"])
        with (patch.object(preflight, "inspect_device", return_value={"status": "candidate_installed"}),
              self.assertRaisesRegex(ValueError, "boot identity changed")):
            preflight.physical_state(shell, INDEX)

    def test_model_archive_proves_actual_members_and_the_expected_context(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "model.zip"
        with ZipFile(path, "w") as archive:
            for name in preflight.SENSEVOICE_MEMBERS:
                archive.writestr(f"sensevoice/{name}", name.encode())
        model_sha = sha256(b"model.bin").hexdigest()
        inventory = preflight.model_inventory(path, model_sha)
        self.assertEqual(inventory["model.bin"], dict(size=9, sha256=model_sha))
        with self.assertRaisesRegex(ValueError, "context differs"):
            preflight.model_inventory(path, "0" * 64)
        with ZipFile(path, "a") as archive:
            archive.writestr("other.txt", b"unexpected")
        with self.assertRaisesRegex(ValueError, "five ordinary SenseVoice"):
            preflight.model_inventory(path, model_sha)

    def test_installed_candidate_reports_missing_and_different_files(self):
        digest = sha256(b"same").hexdigest()
        inventory = {name: dict(size=4, sha256=digest) for name in preflight.SENSEVOICE_MEMBERS}
        replies = []
        for name in preflight.SENSEVOICE_MEMBERS:
            if name == "info.txt":
                replies.append("missing")
            else:
                checksum = "0" * 64 if name == "model.bin" else digest
                replies.append(f"4:42:10:11\n{checksum}  {preflight.EXTERNAL}/{name}")
        shell = Mock(side_effect=[*replies, BOOT])
        first = dict(ordinary_candidate_activity_visible=True, installed_sha256="a" * 64, boot_id=BOOT)
        with patch.object(preflight, "inspect_device", return_value={"status": "candidate_installed"}):
            observed = preflight.installed_model(shell, inventory, first)
        self.assertEqual(observed["members"]["info.txt"]["status"], "missing")
        self.assertEqual(observed["members"]["model.bin"]["status"], "different")
        self.assertEqual(observed["members"]["tokens.txt"]["status"], "match")
        self.assertFalse(observed["all_members_match"])


if __name__ == "__main__":
    unittest.main()
