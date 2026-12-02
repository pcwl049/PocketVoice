"""Verify and package the independent Qwen 1.7B/256 boundary baseline."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
import shlex
from zipfile import ZIP_DEFLATED, ZipFile

from replay_frozen import parse_log


MODEL = "17-256"
MODES = ("base", "turbo-p9999")
STUDY = "cap256-boundary-clean"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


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
            assets = phone["models"][MODEL]
            if family == "paired" and assets.get(runner) != model["runner"][PurePosixPath(runner).name]:
                raise ValueError(f"Measured runner differs from the frozen executable: {path}")
            for directory, hashes, observed in ((runtime, manifest["runtime"], phone["runtime"]),
                                                  (bundle, model["bundle"], assets), (contexts, model["contexts"], assets)):
                if any(observed.get(str(PurePosixPath(directory) / name)) != digest for name, digest in hashes.items()):
                    raise ValueError(f"Recorded device assets differ in {directory}")
            rows = parse_log(log)
            if len(rows) != 8 or [row["wav"] for row in rows] != [PurePosixPath(wav).name for wav in words[i+6:]]:
                raise ValueError(f"Unexpected boundary WAV list: {path}")
            for raw in rows:
                expected = index.pop((mode, batch, raw["wav"]))
                if (not raw["tokens"] or raw["tokens"] != expected["tokens"] or raw["tokens"] != expected["ref_tokens"]
                        or expected["stop"] != ["eos"] or expected["ref_stop"] != ["eos"]
                        or raw["stop"] != "eos" or raw["tokens"][-1] not in (151643, 151645)
                        or {151643, 151645}.intersection(raw["tokens"][:-1])
                        or raw["warm_wall_ms"] != expected["warm_wall_ms"][0]
                        or raw["profile"] != expected["profile"] or expected["exact"] is not True):
                    raise ValueError(f"Boundary tokens, stop or phase timing differ: {path}/{raw['wav']}")
                runs.append(dict(model=MODEL, mode=mode, batch=batch, source=f"{family}/{path.name}", **raw))
    if index:
        raise ValueError(f"Unmatched boundary records in {source}")
    base, turbo = ([row["wav"] for row in runs if row["mode"] == mode] for mode in MODES)
    if len(set(base)) != batches * 8 or base != turbo:
        raise ValueError(f"{family}: power profiles use different or repeated WAVs")
    return runs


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
    paired = audit_run(args.archive, "paired", 3, manifest, phone)
    profiled = audit_run(args.archive, "profile", 1, manifest, phone)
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
        for name in ("baseline-manifest.json", "replay_frozen.py", Path(__file__).name):
            package.write(tools / name, f"tools/{name}")
        for name in {"phone-asset-sha256.json", *(row["source"] for row in paired + profiled)}:
            package.write(args.archive / name, name)
        for family, runs in (("paired", paired), ("profile", profiled)):
            original = (args.archive / family / "results.jsonl").read_text(encoding="utf-8-sig").splitlines()
            filtered = [line for line in original if json.loads(line)["model"] == MODEL]
            package.writestr(f"{family}/results.jsonl", "\n".join(filtered) + "\n")
        package.writestr("replay-tape.jsonl", "".join(json.dumps(row) + "\n" for row in paired))
        if hashes is not None:
            package.writestr("wav-sha256.json", json.dumps(hashes, indent=2) + "\n")
    print(f"{len(paired)} regular and {len(profiled)} instrumented 256-slot rows verified")


if __name__ == "__main__":
    main()
