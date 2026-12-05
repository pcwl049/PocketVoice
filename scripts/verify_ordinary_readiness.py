"""Read-only artifact and installed-package preflight for an ordinary pair."""

import argparse
import hashlib
import ipaddress
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import wave
from zipfile import BadZipFile, ZipFile

PACKAGE = "com.stt.mobile"
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
APK_PATH = re.compile(r"/data/app/[A-Za-z0-9_./=~-]+/base\.apk\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def check_file(root, name, expected):
    path = (root / name).resolve(strict=True)
    require(isinstance(expected, str) and SHA256.fullmatch(expected), f"Invalid fingerprint for {path.name}")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    require(actual == expected, f"Artifact fingerprint mismatch: {path.name}")
    return path


def verify_pair(index_path, replay_path):
    index, replay = read_json(index_path), read_json(replay_path)
    require(index["windows_executable_sha256"] == replay["pc_sha256"]
            and index["android_apk_sha256"] == replay["apk_sha256"]
            and index["model_import_archive"]["sha256"] == replay["model_import_sha256"],
            "Replay is bound to a different PC, APK or model archive")
    verified = {}
    for key in ("pc", "apk", "wav", "timeline", "planned_minutes"):
        verified[key] = check_file(replay_path.parent, replay[key], replay[key + "_sha256"])
    backups = {}
    for key in ("revised_archive", "previous_ordinary_pair", "daily_android_rollback", "model_import_archive"):
        record = index[key]
        backups[key] = check_file(index_path.parent, record["path"], record["sha256"])
    with ZipFile(backups["revised_archive"]) as archive:
        manifest = json.loads(archive.read("manifest.json"))["files"]
        apk_members = [p for p in manifest if p.startswith("Android/") and p.endswith(".apk")]
        require(len(apk_members) == 1, "Expected one APK in the ordinary archive")
        require(manifest["PC/stt_pc.exe"]["sha256"] == replay["pc_sha256"]
                and manifest[apk_members[0]]["sha256"] == replay["apk_sha256"],
                "Archive payload identity differs from the selected pair")
        config = json.loads(archive.read("PC/config.json"))
        require(config["network"].get("use_preferred_audio_capacity") is False
                and config["network"].get("stage_audio") is False
                and config["display"].get("pack_expiring_chatbox") is False,
                "Archive does not contain the ordinary runtime settings")
    with wave.open(str(verified["wav"]), "rb") as reader:
        require((reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) == (16000, 1, 2),
                "Expected mono 16 kHz PCM16")
        samples = reader.getnframes()
    require(samples > 0 and read_json(verified["timeline"])["total_samples"] == samples,
            "Replay length differs from its timeline")
    return dict(candidate_sha256=replay["apk_sha256"], pc_sha256=replay["pc_sha256"],
                model_import_sha256=replay["model_import_sha256"], input_samples=samples,
                verified_files={key: str(path) for key, path in (verified | backups).items()},
                daily_sha256=index["daily_android_rollback"]["sha256"],
                certificate_sha256_from_frozen_index=index["android_signer_sha256"])


def inspect_device(shell, candidate, daily, expected_device):
    device = shell("getprop", "ro.product.device")
    abi = shell("getprop", "ro.product.cpu.abi")
    if shell("getprop", "ro.kernel.qemu") == "1" or abi != "arm64-v8a" or device != expected_device:
        return dict(status="device_incompatible", device=device, abi=abi)
    if "package:" + PACKAGE not in shell("pm", "list", "packages", PACKAGE).splitlines():
        return dict(status="package_absent", device=device, abi=abi)
    installed = shell("pm", "path", PACKAGE)
    path = installed.removeprefix("package:")
    require(installed.startswith("package:") and APK_PATH.fullmatch(path)
            and ".." not in PurePosixPath(path).parts, "Installed package does not have a single ordinary base APK")
    fields = shell("sha256sum", path).split()
    require(len(fields) == 2 and SHA256.fullmatch(fields[0]) and fields[1] == path, "Invalid installed fingerprint")
    actual = fields[0]
    status = "candidate_installed" if actual == candidate else "daily_installed" if actual == daily else "different_apk"
    return dict(status=status, device=device, abi=abi, installed_sha256=actual)


def adb_shell(adb, serial):
    host, port = serial.rsplit(":", 1)
    require(ipaddress.ip_address(host).version == 4 and port.isascii() and port.isdecimal()
            and 0 < int(port) < 65536, "Specify an explicit IPv4 ADB endpoint")

    def shell(*args):
        result = subprocess.run([adb, "-s", serial, "shell", *args], check=True, capture_output=True,
                                text=True, timeout=12)
        return result.stdout.strip()

    return shell


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--serial", help="ADB endpoint to inspect; omit for artifact-only checks")
    parser.add_argument("--device", default="onyx", help="Expected hardware codename")
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    try:
        report = dict(scope="ordinary artifact and installed identity preflight", **verify_pair(args.index, args.replay))
        code = 0
        if args.serial:
            shell = adb_shell(args.adb, args.serial)
            try:
                detail = inspect_device(shell, report["candidate_sha256"], report["daily_sha256"], args.device)
            except (OSError, subprocess.SubprocessError) as error:
                detail = dict(status="device_unavailable", error_type=type(error).__name__)
            report.update(endpoint=args.serial, **detail)
            code = 0 if report["status"] == "candidate_installed" else 2
        else:
            report["status"] = "artifacts_verified"
        with args.out.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
        print(json.dumps(report, indent=2))
        return code
    except (BadZipFile, KeyError, OSError, TypeError, ValueError, wave.Error) as error:
        parser.exit(1, f"Ordinary preflight refused: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
