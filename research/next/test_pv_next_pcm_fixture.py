import hashlib
import struct
import unittest

from pv_next_pcm_fixture import reconstruct
from test_pv_next_delivery_audit import provenance_fixture


class PcmFixtureTests(unittest.TestCase):
    def test_rebuilds_source_and_rejects_plausible_wrong_offset(self):
        records, plan = provenance_fixture()
        records[1]["app_first"] = 0
        records[1]["samples"] = 24
        records[2]["padded_end"] += 1
        captured = struct.pack("<24f", *range(24))
        sent = struct.pack("<10f", *range(10, 18), 0, 0)
        plan["pcm_sha256"] = hashlib.sha256(sent).hexdigest()
        received = [dict(segment=7, samples=10, pcm_sha256=plan["pcm_sha256"])]

        self.assertEqual(reconstruct(records, captured, received)["verified_segments"], received)
        with self.assertRaisesRegex(ValueError, "does not match the admitted"):
            reconstruct(records, captured[:-4], received)
        plan["spans"][0]["capture_first"] += 1
        with self.assertRaisesRegex(ValueError, "differs from the actual TCP"):
            reconstruct(records, captured, received)


if __name__ == "__main__":
    unittest.main()
