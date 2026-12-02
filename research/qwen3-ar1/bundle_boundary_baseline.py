"""Verify and package the independent Qwen 1.7B/256 boundary baseline."""
import argparse
from hashlib import file_digest
import json
import math
from pathlib import Path, PurePosixPath
import re
import shlex
from zipfile import ZIP_DEFLATED, ZipFile

from export_baseline_timings import percentiles
from replay_frozen import parse_log, verify_recorded_assets


MODEL = "17-256"
MODES = ("base", "turbo-p9999")
STUDY = "cap256-boundary-clean"
REQUEST_TIMINGS = ("kv_reset_ms", "mel_ms", "encoder_ms", "prefill_ms", "first_token_wall_ms",
                   "inference_ms", "warm_wall_ms")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def batch_metrics(log):
    lines = log.splitlines()
    memory, temperature, thermal = lines[:3]
    available = re.fullmatch(r"MemAvailable:\s+(\d+) kB", memory)
    status = re.fullmatch(r"Thermal Status: (\d+)", thermal)
    if not available or not status:
        raise ValueError("Missing pre-batch memory or thermal status")
    fields = {}
    for key, prefix in (("encoder_init_ms", "encoder_init_ms,"), ("decoder_init_ms", "init_ms,"),
                        ("command_wall_s", "real "), ("user_cpu_s", "user "), ("system_cpu_s", "sys ")):
        value, = [float(line.removeprefix(prefix)) for line in lines if line.startswith(prefix)]
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"Invalid batch metric: {key}")
        fields[key] = value
    return dict(device_available_kib_before=int(available[1]), battery_c_before=int(temperature) / 10,
                android_thermal_status_before=int(status[1]), **fields)


def audit_run(root, family, batches, manifest, phone):
    index = {}
    source = root / family / "results.jsonl"
    for line in source.read_text(encoding="utf-8-sig").splitlines():
        row = json.loads(line)
        if row["model"] != MODEL:
            continue
        key = (row["mode"], row["batch"], row["wav"])
        if row["study"] != STUDY or key in index:
            raise ValueError(f"Mixed or duplicate boundary runs in {source}")
        index[key] = row
    runs = []
    metrics = []
    for mode in MODES:
        profile = manifest["models"][MODEL]["nominal" if mode == "base" else "turbo"]
        for batch in range(batches):
            path = root / family / f"{STUDY}-17-{mode}-{batch:02d}.log"
            log = path.read_text(encoding="utf-8-sig")
            command, = [line.removeprefix("runner_command,") for line in log.splitlines()
                        if line.startswith("runner_command,")]
            if [line for line in log.splitlines() if line.startswith("exit_code,")] != ["exit_code,0"]:
                raise ValueError(f"Runner did not complete successfully: {path}")
            words = shlex.split(command)
            argv = [i for i, word in enumerate(words) if PurePosixPath(word).name == "qwen3-ar1-17-256"]
            i, = argv
            runner, runtime, bundle, budget, rerank, prefill = words[i:i+6]
            model = manifest["models"][MODEL]
            if (f"PV_QWEN_SEED_MODE={profile['seed_mode']}" not in words
                    or f"PV_BENCH_PAUSE_MS={profile['pause_ms']}" not in words
                    or f"QWEN_HTP_PERFORMANCE={'nominal' if mode == 'base' else 'turbo'}" not in words
                    or (budget, rerank, prefill) != (str(model["max_new_tokens"]), str(int(model["rerank"])), "prefill")):
                raise ValueError(f"Run settings differ from the frozen 256-slot manifest: {path}")
            if mode == "turbo-p9999" and any(setting not in words for setting in (
                    f"PV_RPC_CONTROL_US={profile['rpc_control_us']}", f"PV_RPC_POLL_US={profile['rpc_poll_us']}")):
                raise ValueError(f"Incorrect turbo polling settings: {path}")
            contexts, = [word.partition("=")[2] for word in words if word.startswith("PV_QWEN_CONTEXTS=")]
            verify_recorded_assets(phone, manifest, MODEL, runner, runtime, bundle, contexts,
                                   instrumented=family == "profile")
            rows = parse_log(log)
            if len(rows) != 8 or [row["wav"] for row in rows] != [PurePosixPath(wav).name for wav in words[i+6:]]:
                raise ValueError(f"Unexpected boundary WAV list: {path}")
            for raw in rows:
                if any(not math.isfinite(raw[key]) or raw[key] < 0 for key in REQUEST_TIMINGS):
                    raise ValueError(f"Invalid request timings: {path}/{raw['wav']}")
                expected = index.pop((mode, batch, raw["wav"]))
                if (not raw["tokens"] or raw["tokens"] != expected["tokens"] or raw["tokens"] != expected["ref_tokens"]
                        or expected["stop"] != ["eos"] or expected["ref_stop"] != ["eos"]
                        or raw["stop"] != "eos" or raw["tokens"][-1] not in (151643, 151645)
                        or {151643, 151645}.intersection(raw["tokens"][:-1])
                        or raw["warm_wall_ms"] != expected["warm_wall_ms"][0]
                        or raw["profile"] != expected["profile"] or expected["exact"] is not True):
                    raise ValueError(f"Boundary tokens, stop or phase timing differ: {path}/{raw['wav']}")
                runs.append(dict(model=MODEL, mode=mode, batch=batch, source=f"{family}/{path.name}", **raw))
            metrics.append(dict(mode=mode, batch=batch, source=f"{family}/{path.name}", **batch_metrics(log)))
    if index:
        raise ValueError(f"Unmatched boundary records in {source}")
    base, turbo = ([row["wav"] for row in runs if row["mode"] == mode] for mode in MODES)
    if len(set(base)) != batches * 8 or base != turbo:
        raise ValueError(f"{family}: power profiles use different or repeated WAVs")
    return runs, metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--wav-dir", type=Path, action="append", default=[],
                        help="locally archived WAV directory, repeat for additional sources")
    args = parser.parse_args()
    tools = Path(__file__).resolve().parent
    manifest = read(tools / "baseline-manifest.json")
    phone = read(args.archive / "phone-asset-sha256.json")
    if phone["device_build"] != manifest["device"]["android_build_fingerprint"]:
        raise ValueError("Device build differs from the frozen manifest")
    paired, paired_metrics = audit_run(args.archive, "paired", 3, manifest, phone)
    profiled, profile_metrics = audit_run(args.archive, "profile", 1, manifest, phone)
    references = {row["wav"]: (row["tokens"], row["stop"]) for row in paired if row["mode"] == "base"}
    if (len(references) != 24 or any((ref["tokens"], ref["stop"]) != references[ref["wav"]]
                                    for ref in paired + profiled)):
        raise ValueError("Power profiles or profiled rows differ from the native baseline tape")
    previous = args.archive / "wav-sha256.json"
    hashes = read(previous) if previous.is_file() else None
    if args.wav_dir:
        local = {}
        for name in sorted(references):
            candidates = set()
            for directory in args.wav_dir:
                path = directory / name
                if path.is_file():
                    with path.open("rb") as wav:
                        candidates.add(file_digest(wav, "sha256").hexdigest())
            if len(candidates) != 1:
                raise ValueError(f"Missing or conflicting local WAV: {name}")
            local[name] = candidates.pop()
        if hashes is not None and local != hashes:
            raise ValueError("Local WAV bytes differ from the archived checksums")
        hashes = local
    if hashes is not None and set(hashes) != references.keys():
        raise ValueError("WAV checksum inventory differs from the boundary tape")
    with ZipFile(args.output, "x", compression=ZIP_DEFLATED) as package:
        for name in ("baseline-manifest.json", "replay_frozen.py", "export_baseline_timings.py", Path(__file__).name):
            package.write(tools / name, f"tools/{name}")
        for name in {"phone-asset-sha256.json", *(row["source"] for row in paired + profiled)}:
            package.write(args.archive / name, name)
        for family, runs in (("paired", paired), ("profile", profiled)):
            original = (args.archive / family / "results.jsonl").read_text(encoding="utf-8-sig").splitlines()
            filtered = [line for line in original if json.loads(line)["model"] == MODEL]
            package.writestr(f"{family}/results.jsonl", "\n".join(filtered) + "\n")
        package.writestr("replay-tape.jsonl", "".join(json.dumps(row) + "\n" for row in paired))
        summary = {}
        for family, rows, metrics in (("paired", paired, paired_metrics), ("profile", profiled, profile_metrics)):
            summary[family] = {}
            for mode in MODES:
                arm = [row for row in rows if row["mode"] == mode]
                summary[family][mode] = dict(requests=len(arm), eos=sum(row["stop"] == "eos" for row in arm),
                                             timings=percentiles(arm, REQUEST_TIMINGS),
                                             batches=[row for row in metrics if row["mode"] == mode])
        package.writestr("summary.json", json.dumps(dict(model=MODEL, **summary), indent=2) + "\n")
        if hashes is not None:
            package.writestr("wav-sha256.json", json.dumps(hashes, indent=2) + "\n")
    print(f"{len(paired)} regular and {len(profiled)} instrumented 256-slot rows verified")


if __name__ == "__main__":
    main()
