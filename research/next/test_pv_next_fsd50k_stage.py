import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave
from zipfile import ZIP_DEFLATED
import zlib

from pv_next_fsd50k_stage import LOCAL_HEADER, read_span, stage


class FsdStagingTests(unittest.TestCase):
    def files(self, corrupt_crc=False):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, 44100, 4, "NONE", "PCM"))
            wav.writeframes(bytes((1, 0, 2, 0, 3, 0, 4, 0)))
        payload = buffer.getvalue()
        encoder = zlib.compressobj(wbits=-15)
        packed = encoder.compress(payload) + encoder.flush()
        crc = zlib.crc32(payload) ^ int(corrupt_crc)
        name = b"FSD50K.eval_audio/27.wav"
        header = LOCAL_HEADER.pack(b"PK\x03\x04", 20, 0, ZIP_DEFLATED, 0, 0, crc, len(packed),
                                   len(payload), len(name), 0)
        member = (name.decode(), ZIP_DEFLATED, crc, len(packed), len(payload), 0, 7)
        return member, header + name + packed, payload

    def test_stages_only_crc_verified_pcm(self):
        row = dict(category="keyboard", uploader_group_sha256="a" * 64)
        with TemporaryDirectory() as temp:
            out = Path(temp)
            member, packed, expected = self.files()
            with patch("pv_next_fsd50k_stage.read_span", side_effect=lambda _disk, _offset, size: packed[:size]):
                report = stage(out, "27", row, member)
            self.assertEqual(report["frames"], 4)
            self.assertEqual((out / f"{report['review_id']}.wav").read_bytes(), expected)
            member, corrupted, _ = self.files(corrupt_crc=True)
            with patch("pv_next_fsd50k_stage.read_span", side_effect=lambda _disk, _offset, size: corrupted[:size]):
                with self.assertRaisesRegex(ValueError, "CRC"):
                    stage(out, "27", row, member)

    def test_range_crosses_the_split_at_the_actual_volume_boundary(self):
        class Response(io.BytesIO):
            status = 206

        def open_range(req, timeout):
            first = req.full_url.endswith("one?download=1")
            header = req.headers["Range"]
            self.assertEqual(header, "bytes=2-3" if first else "bytes=0-2")
            response = Response(b"bc" if first else b"def")
            response.headers = {"Content-Range": "bytes 2-3/4" if first else "bytes 0-2/3"}
            return response

        with (patch("pv_next_fsd50k_stage.VOLUMES", (("one", 4), ("two", 3))),
              patch("pv_next_fsd50k_stage.urlopen", side_effect=open_range)):
            self.assertEqual(read_span(0, 2, 5), b"bcdef")


if __name__ == "__main__":
    unittest.main()
