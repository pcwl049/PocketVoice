import unittest
from unittest.mock import Mock

from audit_strict_verifier import check_reference, check_windows


class StrictStopTest(unittest.TestCase):
    def check(self, tape_stop, reason, prompt=254, last=9):
        tape = Mock()
        tape.read_text.return_value = f"{tape_stop}\n8 {last}\n"
        fields = {"prompt_rows": [[prompt]], "token": [[0, 8, 0], [1, last, 0]],
                  "stop": [["eos" if last == 151645 else "limit"]]}
        if reason:
            fields["limit_reason"] = [[reason]]
        return check_reference(fields, tape, 256)[0]

    def test_full_context_can_end_at_requested_limit(self):
        self.assertEqual(self.check("LIMIT", "max_new"), "LIMIT")
        self.assertEqual(self.check("LIMIT", "context_capacity"), "CAPACITY")
        self.assertEqual(self.check("EOS", None, last=151645), "EOS")

    def test_conflicting_or_missing_budget_evidence(self):
        for stop, reason, prompt in [("CAPACITY", "max_new", 254),
                                     ("LIMIT", "context_capacity", 253),
                                     ("LIMIT", None, 254)]:
            with self.subTest(stop=stop, reason=reason, prompt=prompt), self.assertRaises(ValueError):
                self.check(stop, reason, prompt)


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
