"""Read-only preflight for a separately archived PC runtime and ordinary Android replay pair."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import wave
from zipfile import BadZipFile, ZipFile

from verify_ordinary_model_state import EXTERNAL, identity
from verify_ordinary_readiness import PACKAGE, adb_shell, check_file, inspect_device, read_json, require


ONYX = "10.144.0.2:5555"
ROLES = ("pc", "candidate_apk", "model_archive", "original_pc_config")
ROLLBACK = ("daily_rollback_apk", "daily_rollback_context")
INPUTS = ("wav", "timeline", "planned_minutes")
SENSEVOICE_MEMBERS = ("LICENSE.txt", "info.txt", "libmodel.so", "tokens.txt", "model.bin")


def verify_artifacts(index_path, binding_path, input_dir):
    index_bytes = index_path.read_bytes()
    index = json.loads(index_bytes)
    binding = read_json(binding_path)
    require(binding["candidate_pair_sha256"] == sha256(index_bytes).hexdigest(),
            "Replay plan uses a different candidate pair index")
    require(binding["pc_archive_sha256"] == index["pc_archive_sha256"],
            "Replay plan uses a different Windows runtime archive")
    verified = {}
    for role in ROLES + ROLLBACK:
        source = index[role]
        verified[role] = check_file(index_path.parent, source["path"], source["sha256"])
        if role in ROLES:
            require(binding["artifacts"][role] == dict(name=verified[role].name, sha256=source["sha256"]),
                    f"Replay plan artifact differs from the pair index: {role}")
    pc_root = verified["pc"].parent
    require(verified["original_pc_config"] == pc_root / "config.json",
            "Ordinary configuration must belong to the selected Windows runtime")
    runtime = binding["pc_runtime_files"]
    require(runtime["stt_pc.exe"]["sha256"] == index["pc"]["sha256"]
            and runtime["config.json"]["sha256"] == index["original_pc_config"]["sha256"],
            "Runtime inventory disagrees with the selected PC or ordinary configuration")
    for name, row in runtime.items():
        relative = PurePosixPath(name)
        require(relative.parts and not relative.is_absolute() and ".." not in relative.parts
                and "\\" not in name and ":" not in name, "Unexpected runtime inventory path")
        path = pc_root / Path(*relative.parts)
        if path not in (verified["pc"], verified["original_pc_config"]):
            path = check_file(pc_root, name, row["sha256"])
        require(path.is_relative_to(pc_root) and path.stat().st_size == row["size"],
                f"Windows runtime member escaped its directory or changed size: {name}")
    for key in INPUTS:
        row = binding["inputs"][key]
        require(PurePosixPath(row["name"]).name == row["name"] and "\\" not in row["name"] and ":" not in row["name"],
                "Unexpected replay input path")
        verified[key] = check_file(input_dir, row["name"], row["sha256"])
        require(verified[key].parent == input_dir.resolve(), "Replay input escaped the selected input directory")
    with wave.open(str(verified["wav"]), "rb") as wav:
        require(wav.getparams()[:4] == (1, 2, binding["sample_rate"], binding["planned_samples"])
                and binding["sample_rate"] == 16000, "Replay input is not the bound 16 kHz mono PCM16 workload")
    require(binding["model_context"]["firmware"] == index["firmware"]
            and binding["expected_advertised_capacity_samples"] == index["expected_advertised_capacity_samples"],
            "Firmware or advertised capacity differs from the replay binding")
    return index, dict(binding_sha256=sha256(binding_path.read_bytes()).hexdigest(),
                       pc_sha256=index["pc"]["sha256"], candidate_sha256=index["candidate_apk"]["sha256"],
                       daily_rollback_sha256=index["daily_rollback_apk"]["sha256"],
                       model_context_sha256=binding["model_context"]["sha256"],
                       verified_runtime_members=len(runtime), planned_samples=binding["planned_samples"])


def physical_state(shell, index):
    boot = shell("cat", "/proc/sys/kernel/random/boot_id")
    require(re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", boot), "Missing Android boot identity")
    state = inspect_device(shell, index["candidate_apk"]["sha256"], index["daily_rollback_apk"]["sha256"], "onyx")
    if state["status"] not in ("candidate_installed", "daily_installed"):
        return state
    firmware = shell("getprop", "ro.build.fingerprint")
    display = shell("dumpsys display | grep -m1 mScreenState")
    trust = shell("dumpsys trust | grep -m1 '(current):.*deviceLocked='")
    match_display = re.search(r"\bmScreenState=([A-Z_]+)", display)
    match_lock = re.search(r"\bdeviceLocked=([01])", trust)
    require(match_display and match_lock and shell("cat", "/proc/sys/kernel/random/boot_id") == boot,
            "Display, lock or boot identity changed during preflight")
    screen, locked = match_display[1], match_lock[1] == "1"
    visible = screen == "ON" and not locked and PACKAGE + "/" in shell(
        "dumpsys activity activities | grep -m1 topResumedActivity || true")
    return dict(state, boot_id=boot, firmware_matches=firmware == index["firmware"], screen_state=screen,
                keyguard_locked=locked, ordinary_activity_visible=visible,
                ordinary_candidate_activity_visible=(visible and firmware == index["firmware"]
                                                     and state["status"] == "candidate_installed"))


def model_inventory(path, context_sha):
    expected = {f"sensevoice/{name}" for name in SENSEVOICE_MEMBERS}
    inventory = {}
    with ZipFile(path) as archive:
        require(len(archive.namelist()) == len(expected) and set(archive.namelist()) == expected,
                "Expected the five ordinary SenseVoice model archive members")
        for name in SENSEVOICE_MEMBERS:
            info = archive.getinfo(f"sensevoice/{name}")
            require(info.file_size > 0, "Empty SenseVoice model archive member")
            with archive.open(info) as stream:
                inventory[name] = dict(size=info.file_size, sha256=file_digest(stream, "sha256").hexdigest())
    require(inventory["model.bin"]["sha256"] == context_sha, "SenseVoice archive context differs from the replay binding")
    return inventory


def installed_model(shell, inventory, initial):
    require(initial["ordinary_candidate_activity_visible"], "Expected the ordinary candidate Activity")
    rows = {}
    for name in SENSEVOICE_MEMBERS:
        path = EXTERNAL + "/" + name
        result = shell(
            f'set -e; test ! -L {EXTERNAL}; test ! -L {path}; '
            f'if test ! -f {path}; then echo missing; else '
            f'first=$(stat -c "%s:%i:%Y:%Z" {path}); printf "%s\n" "$first"; '
            f'sha256sum {path}; test "$(stat -c "%s:%i:%Y:%Z" {path})" = "$first"; fi'
        )
        if result == "missing":
            rows[name] = dict(status="missing")
            continue
        stat, checksum = result.splitlines()
        size = int(stat.split(":", 1)[0])
        digest = identity(checksum, path)
        rows[name] = dict(status="match" if dict(size=size, sha256=digest) == inventory[name] else "different",
                          size=size, sha256=digest)
    final = inspect_device(shell, initial["installed_sha256"], None, "onyx")
    require(final["status"] == "candidate_installed"
            and shell("cat", "/proc/sys/kernel/random/boot_id") == initial["boot_id"],
            "Candidate APK or boot changed during model observation")
    return dict(scope="imported external SenseVoice members", members=rows,
                all_members_match=all(row["status"] == "match" for row in rows.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("index", "binding", "input-dir", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--adb", help=f"ADB executable for read-only observation over {ONYX}")
    parser.add_argument("--check-installed-model", action="store_true",
                        help="Compare imported model members when the ordinary candidate Activity is visible")
    args = parser.parse_args()
    if args.check_installed_model and not args.adb:
        parser.error("--check-installed-model requires --adb")
    try:
        index, report = verify_artifacts(args.index, args.binding, args.input_dir)
        report["scope"] = "ordinary replay artifact identity and read-only physical readiness"
        if args.adb:
            shell = adb_shell(args.adb, ONYX)
            try:
                report["device"] = physical_state(shell, index)
                if args.check_installed_model:
                    if report["device"].get("ordinary_candidate_activity_visible"):
                        archive = args.index.parent / index["model_archive"]["path"]
                        inventory = model_inventory(archive, report["model_context_sha256"])
                        report["installed_model"] = installed_model(shell, inventory, report["device"])
                    else:
                        report["installed_model"] = dict(status="ordinary_candidate_activity_not_visible")
            except subprocess.SubprocessError as error:
                if "device" in report:
                    report["installed_model"] = dict(status="model_observation_failed", error_type=type(error).__name__)
                else:
                    report["device"] = dict(status="device_unavailable", error_type=type(error).__name__)
        with args.out.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2)
            output.write("\n")
        print(json.dumps(report, indent=2))
    except (BadZipFile, KeyError, OSError, TypeError, ValueError, wave.Error) as error:
        parser.exit(1, f"Ordinary replay preflight refused: {error}\n")


if __name__ == "__main__":
    main()
