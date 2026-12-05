import unittest
from unittest.mock import Mock, patch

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


if __name__ == "__main__":
    unittest.main()
