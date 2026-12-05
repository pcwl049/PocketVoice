"""Tiny local fixtures only; no real archive, network, or device required."""
from __future__ import annotations

import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import import_librispeech_dev as libri
from pv_next_eval import load_jsonl, validate_manifest


def fake_flac(samples, tail):
    # Only STREAMINFO is parsed. Synthetic tail is not a real FLAC frame.
    packed = (16000 << 44) | (15 << 36) | samples
    return b"fLaC\x80\x00\x00\x22" + bytes(10) + packed.to_bytes(8, "big") + bytes(16) + tail


def fixture_items():
    items = [
        ("LibriSpeech/LICENSE.TXT", b"synthetic license snapshot"),
        ("LibriSpeech/SPEAKERS.TXT", (
            b"; reader metadata\n1 | F | dev-clean | 0.1 | Reader One\n"
            b"2 | M | dev-clean | 0.1 | Reader Two\n"
        )),
    ]
    for reader, chapter, n in [(1, 10, 2), (1, 11, 2), (2, 10, 1)]:
        base = f"LibriSpeech/dev-clean/{reader}/{chapter}"
        ids = [f"{reader}-{chapter}-{i:04}" for i in range(n)]
        for uid in ids:
            items.append((f"{base}/{uid}.flac", fake_flac(16000, uid.encode("ascii"))))
        items.append((f"{base}/{reader}-{chapter}.trans.txt", "".join(
            f"{uid} READ BY READER {reader}\n" for uid in ids
        ).encode("utf-8")))
    return items


def pack(items):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, value in items:
            if isinstance(name, tarfile.TarInfo):
                tar.addfile(name, io.BytesIO(value))
            else:
                member = tarfile.TarInfo(name)
                member.size = len(value)
                tar.addfile(member, io.BytesIO(value))
    return buffer.getvalue()


class LibriSpeechDevTests(unittest.TestCase):
    def test_index_reader_chapter_separation_and_determinism(self):
        items = fixture_items()
        audio, refs, license_blob = libri.index_archive(io.BytesIO(pack(items)))
        self.assertEqual(len(audio), 5)
        self.assertEqual(len(refs), 5)
        self.assertEqual(license_blob, items[0][1])
        other, _, _ = libri.index_archive(io.BytesIO(pack(list(reversed(items)))))
        selected = libri.selection(audio, 20261203, 10, 2)
        self.assertEqual(libri.selection(other, 20261203, 10, 2), selected)
        self.assertEqual(len(selected), 3, "multi-chapter reader must not get multiple caps")
        self.assertEqual({audio[i][0] for i in selected[:2]}, {"1", "2"})
        rows, _, _ = libri.make_rows(libri.selected_audio(io.BytesIO(pack(items)), set(audio)), audio, refs,
                                   libri.digest(license_blob))
        first_reader = [r for r in rows if r["true_speaker_id"] == "librispeech:reader:1"]
        self.assertEqual(len({r["chapter_id"] for r in first_reader}), 2)
        self.assertEqual(len({r["split_group_id"] for r in first_reader}), 1)
        for row in rows:
            for key in ("session_id", "session_id_basis", "recorded_at", "recording_date_evidence",
                        "allowed_memory_cutoff", "parent_recording_id"):
                self.assertIsNone(row[key])

    def test_rejects_non_dev_and_unsafe_members(self):
        symlink = tarfile.TarInfo("LibriSpeech/dev-clean/1/10/1-10-0000.flac")
        symlink.type = tarfile.SYMTYPE
        symlink.linkname = "../../evil"
        hardlink = tarfile.TarInfo("LibriSpeech/SPEAKERS.TXT")
        hardlink.type = tarfile.LNKTYPE
        hardlink.linkname = "LibriSpeech/LICENSE.TXT"
        for item in [
            ("LibriSpeech/test-clean/1/10/1-10-0000.flac", b"test"),
            ("LibriSpeech/dev-other/1/10/1-10-0000.flac", b"other"),
            ("LibriSpeech/dev-clean/../LICENSE.TXT", b"traversal"),
            ("C:/LibriSpeech/LICENSE.TXT", b"drive"),
            ("LibriSpeech\\LICENSE.TXT", b"backslash"),
            ("/LibriSpeech/LICENSE.TXT", b"absolute"),
            ("LibriSpeech/LICENSE.TXT", b"duplicate"),
            (symlink, b""),
            (hardlink, b""),
        ]:
            with self.subTest(name=item[0]), self.assertRaises(ValueError):
                libri.index_archive(io.BytesIO(pack(fixture_items() + [item])))

    def test_rejects_missing_refs_or_unknown_reader(self):
        items = fixture_items()
        with self.assertRaisesRegex(ValueError, "inventory mismatch"):
            libri.index_archive(io.BytesIO(pack(items[:-1])))
        items[1] = ("LibriSpeech/SPEAKERS.TXT", b"1 | F | test-clean | 0.1 | Wrong split\n")
        with self.assertRaisesRegex(ValueError, "official dev-clean speaker"):
            libri.index_archive(io.BytesIO(pack(items)))

    def test_rejects_wrong_flac_metadata(self):
        for payload in (b"not flac", fake_flac(0, b"x")):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                libri.flac_stream_info(payload)
        self.assertEqual(libri.flac_stream_info(fake_flac(123456, b"x")), (16000, 1, 123456))

    def test_checksum_rights_and_evaluator_manifest(self):
        items = fixture_items()
        archive = pack(items)
        sha = libri.digest(archive)
        revision = "fixture:" + sha
        receipt = {"schema_version": 1, "dataset_name": "librispeech",
                   "upstream_revision": revision, "archive_name": libri.ARCHIVE, "archive_sha256": sha,
                   "license_id": "CC-BY-4.0", "license_sha256": libri.digest(items[0][1]),
                   "purpose": "internal_development_eval", "decision": "approved", "scope": "local_D-dev_only",
                   "approver": "fixture steward", "checked_date": "2026-01-01", "attribution": "Fixture only"}
        with tempfile.TemporaryDirectory(prefix="pv-next-libritest-") as tmp:
            root = Path(tmp)
            archive_path = root / libri.ARCHIVE
            archive_path.write_bytes(archive)
            with patch.multiple(libri, SHA256=sha, SIZE=len(archive), REVISION=revision):
                with self.assertRaisesRegex(ValueError, "rights receipt"):
                    libri.load_bundle(archive_path, {**receipt, "purpose": "training_distillation"})
                with self.assertRaisesRegex(ValueError, "rights receipt"):
                    libri.load_bundle(archive_path, {**receipt, "license_sha256": "0" * 64})
                archive_path.write_bytes(archive[:-1] + bytes([archive[-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                    libri.load_bundle(archive_path, receipt)
                archive_path.write_bytes(archive)
                files, report = libri.load_bundle(archive_path, receipt)
                self.assertEqual(report["selected_english_utterances"], 5)
                self.assertEqual(report["selected_english_readers"], 2)
                self.assertEqual(report["english_utterance_shortfall"], 95)
                self.assertEqual(report["english_reader_shortfall"], 8)
                output = root / "output"
                libri.write_bundle(output, files)
                with self.assertRaises(FileExistsError):
                    libri.write_bundle(output, files)
                rows = list(load_jsonl(output / "manifest.jsonl"))
                _, split_hash = validate_manifest(rows)
                self.assertEqual(split_hash, report["split_hash"])
                self.assertEqual(report, json.loads((output / "report.json").read_text()))
                for row in rows:
                    self.assertEqual(row["source_split"], libri.SPLIT)
                    self.assertEqual(row["research_role"], "D-dev")
                    self.assertEqual(row["split"], "development")
                    self.assertEqual(row["end_sample"], 16000)
                    self.assertEqual(libri.digest((output / row["audio_path"]).read_bytes()), row["audio_sha256"])
                    self.assertEqual(libri.digest((output / row["reference_text_path"]).read_bytes()),
                                     row["reference_sha256"])


if __name__ == "__main__":
    unittest.main()
