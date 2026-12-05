from dataclasses import replace
import unittest

from pv_next_publication import Event, Publication, advance_epoch, reduce_publication


class PublicationTest(unittest.TestCase):
    def setUp(self):
        self.empty = Publication("session", "segment", 5)

    def event(self, revision, kind, text=b"", committed_bytes=0):
        return Event("session", "segment", 5, revision, kind, text, committed_bytes)

    def apply(self, state, event, final=None):
        result = reduce_publication(state, event)
        self.assertEqual((result.status, result.publish_final), ("accepted", final))
        self.assertIsNot(result.state, state)
        return result.state

    def rejects(self, state, event, status):
        result = reduce_publication(state, event)
        self.assertIs(result.state, state)
        self.assertEqual((result.status, result.publish_final), (status, None))

    def test_final_wrapper_and_terminal_absorption(self):
        event = self.event(6, "final", b"whole segment")
        final = self.apply(self.empty, event, event.text)
        self.assertEqual((final.committed, final.terminal), (event.text, "final"))
        self.rejects(final, event, "duplicate")
        self.rejects(final, self.event(5, "provisional", b"late"), "stale")
        self.rejects(final, self.event(7, "cancelled"), "terminal")
        self.rejects(final, self.event(8, "final", b"late"), "terminal")
        self.apply(self.empty, self.event(0, "final"), b"")

    def test_cancel_wins_and_preserves_committed_prefix(self):
        state = self.apply(self.empty, self.event(0, "committed", b"ok draft", 2))
        event = self.event(1, "cancelled")
        state = self.apply(state, event)
        self.assertEqual((state.committed, state.preview, state.terminal), (b"ok", b"ok", "cancelled"))
        self.rejects(state, event, "duplicate")
        self.rejects(state, self.event(2, "final", b"okay"), "terminal")

    def test_scope_reconnect_and_unchanged_state_on_reject(self):
        state = self.apply(self.empty, self.event(9, "committed", b"yes draft", 3))
        valid = self.event(10, "final", b"yes")
        for wrong in (replace(valid, session="other"), replace(valid, segment="other"),
                      replace(valid, epoch=6)):
            self.rejects(state, wrong, "wrong_scope")
        self.rejects(state, replace(valid, revision=9), "invalid")
        with self.assertRaises(ValueError):
            advance_epoch(state, 5)
        after = advance_epoch(state, 6)
        self.assertEqual(after.preview, b"yes")
        self.rejects(after, valid, "wrong_scope")
        final = self.apply(after, replace(valid, epoch=6, revision=0), b"yes")
        self.rejects(advance_epoch(final, 7), replace(valid, epoch=7), "terminal")

    def test_utf8_prefix_is_exact_and_monotonic(self):
        prefix = "\u4f60\U0001f680".encode()
        state = self.apply(self.empty, self.event(0, "committed", prefix + b" first", len(prefix)))
        state = self.apply(state, self.event(2, "provisional", prefix + b" second", len(prefix)))
        self.assertEqual(state.committed, prefix)
        self.rejects(state, self.event(1, "final", prefix), "stale")
        for event in (
            self.event(3, "committed", prefix, len(prefix) - 1),
            self.event(3, "committed", prefix + b"\xff", len(prefix)),
            self.event(3, "final", prefix[:-1]),
            self.event(3, "final", b"different"),
            self.event(3, "committed", prefix, len(prefix) - 4),
            self.event(3, "provisional", prefix + b" change", len(prefix) + 1),
            self.event(3, "final", prefix + b"!", len(prefix)),
        ):
            self.rejects(state, event, "invalid")
        self.apply(state, self.event(3, "final", prefix + b"!"), prefix + b"!")

    def test_invalid_state_inputs_never_spend_revision(self):
        for event in (
            self.event(-1, "final", b"wrong"),
            self.event(True, "final", b"wrong"),
            self.event(0, "committed", b"foo", True),
            self.event(0, "committed", b"foo", 4),
            self.event(0, "cancelled", b"anything"),
            self.event(0, "final", b"\xed\xa0\x80"),
        ):
            self.rejects(self.empty, event, "invalid")
        self.apply(self.empty, self.event(0, "final", b"ok"), b"ok")


if __name__ == "__main__":
    unittest.main()
