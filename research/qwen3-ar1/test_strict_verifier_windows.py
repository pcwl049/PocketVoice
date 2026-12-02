import unittest

from audit_strict_verifier import check_windows


class StrictWindowTest(unittest.TestCase):
    def check(self, visible, drafts, native, accepted):
        admissions = [(i, d, d, n) for i, (d, n) in enumerate(zip(drafts, native, strict=True), 1)]
        fields = {"continuous_round": [(50, visible, accepted, 1 + len(admissions))]}
        return check_windows(fields, admissions, 50)

    def test_correction_can_end_window_early(self):
        self.assertEqual(self.check(4, [7, 8], [7, 9], 1), 3)

    def test_correction_needs_visible_lane(self):
        with self.assertRaises(ValueError):
            self.check(1, [7, 8], [7, 9], 1)

    def test_all_accepted_rows_account_for_visible_width(self):
        with self.assertRaises(ValueError):
            self.check(3, [7, 8], [7, 8], 2)

    def test_corrected_eos_truncates_visible_width(self):
        self.assertEqual(self.check(2, [7, 8], [7, 151645], 1), 3)
        with self.assertRaises(ValueError):
            self.check(3, [7, 8], [7, 151645], 1)


if __name__ == "__main__":
    unittest.main()
