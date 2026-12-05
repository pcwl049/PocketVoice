import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import wave
from zipfile import ZipFile

from verify_ordinary_readiness import inspect_device, verify_pair


class ReadinessTests(unittest.TestCase):
    def test_device_identity_is_checked_without_modification_commands(self):
        base = "/data/app/~~opaque/com.stt.mobile-opaque/base.apk"
        reply = {
            ("getprop", "ro.product.device"): "onyx",
            ("getprop", "ro.product.cpu.abi"): "arm64-v8a",
            ("getprop", "ro.kernel.qemu"): "",
            ("pm", "list", "packages", "com.stt.mobile"): "package:com.stt.mobile",
            ("pm", "path", "com.stt.mobile"): "package:" + base,
            ("sha256sum", base): f"{'a' * 64}  {base}",
        }
        def inspect():
            return inspect_device(lambda *args: reply[args], "a" * 64, "b" * 64, "onyx")["status"]

        self.assertEqual(inspect(), "candidate_installed")
        reply[("sha256sum", base)] = f"{'b' * 64}  {base}"
        self.assertEqual(inspect(), "daily_installed")
        reply[("pm", "path", "com.stt.mobile")] += "\npackage:" + base
        with self.assertRaisesRegex(ValueError, "single ordinary"):
            inspect()
        reply[("getprop", "ro.kernel.qemu")] = "1"
        self.assertEqual(inspect(), "device_incompatible")

    def test_frozen_pair_rejects_changed_audio_and_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def write(name, data):
                (root / name).write_bytes(data)
                return hashlib.sha256(data).hexdigest()

            def json_file(name, data):
                return write(name, json.dumps(data).encode())

            replay = {}
            for key in ("pc", "apk", "timeline", "planned_minutes"):
                file = f"{key}.fixture"
                replay[key] = file
                replay[key + "_sha256"] = json_file(file, {"kind": key, "total_samples": 8})
            with wave.open(str(root / "speech.wav"), "wb") as writer:
                writer.setparams((1, 2, 16000, 0, "NONE", ""))
                writer.writeframes(bytes(16))
            replay["wav"] = "speech.wav"
            replay["wav_sha256"] = hashlib.sha256((root / replay["wav"]).read_bytes()).hexdigest()
            replay["model_import_sha256"] = write("model.fixture", b"model")
            with ZipFile(root / "ordinary.zip", "w") as archive:
                archive.writestr("manifest.json", json.dumps({"files": {
                    "PC/stt_pc.exe": {"sha256": replay["pc_sha256"]},
                    "Android/candidate.apk": {"sha256": replay["apk_sha256"]},
                }}))
                archive.writestr("PC/config.json", json.dumps(dict(
                    network=dict(use_preferred_audio_capacity=False, stage_audio=False),
                    display=dict(pack_expiring_chatbox=False),
                )))
            index = dict(windows_executable_sha256=replay["pc_sha256"], android_apk_sha256=replay["apk_sha256"],
                         android_signer_sha256="e" * 64,
                         revised_archive=dict(path="ordinary.zip", sha256=hashlib.sha256(
                             (root / "ordinary.zip").read_bytes()).hexdigest()),
                         model_import_archive=dict(path="model.fixture", sha256=replay["model_import_sha256"]),
                         previous_ordinary_pair=dict(path="previous.zip", sha256=write("previous.zip", b"previous")),
                         daily_android_rollback=dict(path="daily.apk", sha256=write("daily.apk", b"daily")))
            json_file("index.json", index)
            json_file("replay.json", replay)
            self.assertEqual(verify_pair(root / "index.json", root / "replay.json")["input_samples"], 8)
            write("speech.wav", b"changed")
            with self.assertRaisesRegex(ValueError, "fingerprint mismatch: speech"):
                verify_pair(root / "index.json", root / "replay.json")
            replay["pc_sha256"] = "f" * 64
            json_file("replay.json", replay)
            with self.assertRaisesRegex(ValueError, "bound to a different PC"):
                verify_pair(root / "index.json", root / "replay.json")


if __name__ == "__main__":
    unittest.main()
