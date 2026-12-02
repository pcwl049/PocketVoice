"""Replay a frozen AR1 manifest against caller-supplied assets and WAV tapes."""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess


LIMIT_REASONS = {"context_capacity", "max_new"}


def run_shell(adb, words, timeout=60):
    command = shlex.join(words)
    result = subprocess.run([*adb, "shell", command], check=True, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return result.stdout, command


def verify_files(adb, directory, expected):
    paths = {str(PurePosixPath(directory) / name): digest for name, digest in expected.items()}
    raw, _ = run_shell(adb, ["sha256sum", *paths], timeout=180)
    actual = {}
    for line in raw.splitlines():
        digest, path = line.split(maxsplit=1)
        actual[path.strip()] = digest
    difference = [path for path, digest in paths.items() if actual.get(path) != digest]
    if difference:
        raise ValueError(f"Frozen asset fingerprint mismatch: {difference}")


def verify_recorded_assets(phone, manifest, model_id, runner, runtime, bundle, contexts, instrumented=False):
    model = manifest["models"][model_id]
    assets = phone["models"][model_id]
    runner_name = PurePosixPath(runner).name
    if not instrumented and assets.get(runner) != model["runner"][runner_name]:
        raise ValueError(f"Recorded runner differs from the frozen executable: {runner}")
    for directory, hashes, observed in ((runtime, manifest["runtime"], phone["runtime"]),
                                          (bundle, model["bundle"], assets), (contexts, model["contexts"], assets)):
        if any(observed.get(str(PurePosixPath(directory) / name)) != digest for name, digest in hashes.items()):
            raise ValueError(f"Recorded device assets differ in {directory}")


def parse_log(text):
    rows = []
    for line in text.splitlines():
        key, _, data = line.partition(",")
        if key == "wav":
            rows.append(dict(wav=data, tokens=[]))
        elif rows and key == "token":
            index, token, _ = data.split(",")
            if int(index) != len(rows[-1]["tokens"]):
                raise ValueError(f"Unexpected token index in {rows[-1]['wav']}")
            rows[-1]["tokens"].append(int(token))
        elif rows and key in {"stop", "limit_reason"}:
            if key in rows[-1]:
                raise ValueError(f"Duplicate stop evidence in {rows[-1]['wav']}")
            rows[-1][key] = data
        elif rows and key in {"profile", "graph_calls", "request_usage"}:
            rows[-1][key] = [float(x) for x in data.split(",")]
        elif rows and key.endswith("_ms"):
            rows[-1][key] = float(data)
    for row in rows:
        check_stop(row)
    return rows


def check_stop(row):
    stop, reason = row.get("stop"), row.get("limit_reason")
    if stop not in {"eos", "limit"} or (reason is not None and (stop != "limit" or reason not in LIMIT_REASONS)):
        raise ValueError(f"Invalid stop evidence in {row['wav']}")


def same_trace(expected, observed):
    return (expected["tokens"] == observed["tokens"] and expected["stop"] == observed["stop"]
            and ("limit_reason" not in expected or expected["limit_reason"] == observed.get("limit_reason")))


def read_tape(path, model, mode):
    rows = []
    profile = "turbo-p9999" if mode == "turbo" else "base"
    with path.open(encoding="utf-8") as tape:
        for line in tape:
            row = json.loads(line)
            if "model" in row and (row["model"] != model or row["mode"] != profile):
                continue
            for part in row.get("segments", [row]):
                wav = part["wav"]
                if not re.fullmatch(r"[A-Za-z0-9_.-]+\.wav", wav):
                    raise ValueError(f"Invalid tape WAV name: {wav}")
                stop = part["stop"]
                if isinstance(stop, list):
                    stop = stop[0]
                row = dict(wav=wav, tokens=part["tokens"], stop=stop)
                if "limit_reason" in part:
                    row["limit_reason"] = part["limit_reason"]
                check_stop(row)
                rows.append(row)
    if not rows:
        raise ValueError("No matching WAV entries in the replay tape")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--model", choices=("06", "17", "17-256"), required=True)
    parser.add_argument("--mode", choices=("nominal", "turbo"), default="nominal")
    for option in ("runtime", "runner-dir", "bundle", "contexts", "wavs"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--tape", type=Path, required=True)
    parser.add_argument("--wav-manifest", type=Path, help="SHA-256 map of the frozen WAV files")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--skip-asset-verification", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.batch <= 32 or (args.limit is not None and args.limit < 1):
        parser.error("batch must be 1 to 32 and limit must be positive")
    manifest = json.loads(Path(__file__).with_name("baseline-manifest.json").read_text(encoding="utf-8"))
    model = manifest["models"][args.model]
    tape = read_tape(args.tape, args.model, args.mode)[:args.limit]
    wav_hashes = None
    if args.wav_manifest:
        hashes = json.loads(args.wav_manifest.read_text(encoding="utf-8"))
        names = sorted({row["wav"] for row in tape})
        if any(not re.fullmatch(r"[a-f0-9]{64}", hashes.get(name, "")) for name in names):
            raise ValueError("Missing or invalid checksum for a requested WAV")
        wav_hashes = [(name, hashes[name]) for name in names]
    adb = ["adb", "-s", args.serial]
    device, _ = run_shell(adb, ["getprop", "ro.product.device"])
    soc, _ = run_shell(adb, ["getprop", "ro.soc.model"])
    if (device.strip(), soc.strip()) != (manifest["device"]["codename"], manifest["device"]["soc"]):
        raise ValueError(f"Unexpected device: {device.strip()} / {soc.strip()}")
    version, _ = run_shell(adb, ["getprop", "ro.build.fingerprint"])
    if version.strip() != manifest["device"]["android_build_fingerprint"] and not args.skip_asset_verification:
        raise ValueError("Device build fingerprint differs from the frozen runtime")
    if wav_hashes:
        for offset in range(0, len(wav_hashes), 100):
            verify_files(adb, args.wavs, dict(wav_hashes[offset:offset+100]))
    if not args.skip_asset_verification:
        verify_files(adb, args.runtime, manifest["runtime"])
        for section, directory in (("runner", args.runner_dir), ("bundle", args.bundle), ("contexts", args.contexts)):
            verify_files(adb, directory, model[section])

    profile = model[args.mode]
    settings = {
        "LD_LIBRARY_PATH": args.runtime,
        "ADSP_LIBRARY_PATH": args.runtime,
        "QWEN_HTP_SHARED_IO": 1,
        "QWEN_HTP_PERFORMANCE": args.mode,
        "PV_QWEN_CONTEXTS": args.contexts,
        "PV_QWEN_SEED_MODE": profile["seed_mode"],
        "PV_BENCH_PAUSE_MS": profile["pause_ms"],
    }
    if args.mode == "turbo":
        settings.update(PV_RPC_CONTROL_US=profile["rpc_control_us"], PV_RPC_POLL_US=profile["rpc_poll_us"])
    runner = str(PurePosixPath(args.runner_dir) / next(iter(model["runner"])))
    exact = 0
    with args.output.open("x", encoding="utf-8") as output:
        for index in range(0, len(tape), args.batch):
            expected = tape[index:index + args.batch]
            command = ["env", *(f"{key}={value}" for key, value in settings.items()),
                       "nice", "-n", "15", "timeout", "90", runner, args.runtime, args.bundle,
                       str(model["max_new_tokens"]), str(int(model["rerank"])), "prefill"]
            command += [str(PurePosixPath(args.wavs) / row["wav"]) for row in expected]
            raw, invocation = run_shell(adb, command, timeout=105)
            actual = parse_log(raw)
            for ref, got in zip(expected, actual, strict=True):
                if ref["wav"] != got["wav"] or "stop" not in got:
                    raise ValueError(f"Incomplete runner response: {got['wav']}")
                same = same_trace(ref, got)
                exact += int(same)
                output.write(json.dumps(dict(**got, expected=ref, exact=same, command=invocation)) + "\n")
            output.flush()
    print(f"{exact}/{len(tape)} tokens and stop reasons matched")
    return int(exact != len(tape))


if __name__ == "__main__":
    raise SystemExit(main())
