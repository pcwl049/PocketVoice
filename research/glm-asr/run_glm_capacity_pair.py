"""Plan or run the frozen GLM 128/256-slot comparison using staged device files."""
import argparse
from contextlib import contextmanager, nullcontext
import json
import math
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess

from profile_glm_ascend import PROFILE, read_log
from score_glm_ascend import read, validate_tape
from verify_glm_bundle import asset_groups, check_file, run_shell, verify_files


ROOT = Path(__file__).resolve().parent
EVIDENCE = ROOT / "evidence"


def plan(args):
    cantonese = read(EVIDENCE / "cantonese-capacity-replay.json")
    upper = read(EVIDENCE / "decoder-256-upper-boundary.json")
    manifests = {128: read(ROOT / "model-bundle-manifest.json"), 256: read(ROOT / "model-bundle-256-manifest.json")}
    bundles = {128: args.bundle_128, 256: args.bundle_256}
    runners = {128: args.runner_128, 256: args.runner_256}
    cases = (
        ("cantonese-128", 128, cantonese["prompt_tokens"], 32, args.cantonese, cantonese["archived_bf16_128"]),
        ("cantonese-256", 256, cantonese["prompt_tokens"], 32, args.cantonese, cantonese["replay_bf16_256"]),
        ("upper-rejected-128", 128, upper["prompt_tokens"], 4, args.upper, None),
        ("upper-capacity", 256, upper["prompt_tokens"], 4, args.upper, upper["bf16"]),
        ("upper-limit", 256, upper["prompt_tokens"], 1, args.upper, {**upper["bf16"], "stop": "limit"}),
    )
    prefix = ["env", "-u", "PV_GLM_AUDIO_REFERENCE", "-u", "PV_GLM_TRACE", "-u", "PV_GLM_TRACE_TOKEN",
              "-u", "PV_GLM_DECODER_OVERRIDE", f"LD_LIBRARY_PATH={args.runtime}", f"ADSP_LIBRARY_PATH={args.runtime}",
              "QWEN_HTP_SHARED_IO=1", "QWEN_HTP_PERFORMANCE=nominal", "PV_GLM_PROFILE=1"]
    rows = []
    for name, slots, prompt, requested, fixture, reference in cases:
        override = [f"PV_GLM_DECODER_OVERRIDE={bundles[128]}/prompt-calibration"] if slots == 128 else []
        command = [*prefix, *override, "timeout", "95", runners[slots], args.runtime, bundles[slots], fixture,
                   str(prompt), str(requested)]
        row = dict(name=name, slots=slots, prompt_tokens=prompt, requested=requested, command=command)
        if reference is None:
            row["expected_error"] = "GLM prompt exceeds 128-slot context"
        else:
            validate_tape(name, "frozen BF16", reference["tokens"], reference["stop"], prompt,
                          slots=slots, max_new_tokens=requested)
            row.update(reference_tokens=reference["tokens"], reference_stop=reference["stop"])
        rows.append(row)
    checks = [(args.runtime, asset_groups(manifests[128], False)["runtime"])]
    if manifests[128]["runtime"] != manifests[256]["runtime"]:
        raise ValueError("The capacity candidates use different frozen runtimes")
    for slots in (128, 256):
        checks.append((bundles[slots], asset_groups(manifests[slots], False)["bundle"]))
        runner = PurePosixPath(runners[slots])
        checks.append((str(runner.parent), {runner.name: upper["android_profile_runners"][str(slots)]}))
    checks.extend(((args.cantonese, cantonese["inputs"]), (args.upper, upper["inputs"])))
    return rows, checks


def staging_inventory(build, sdk, checks):
    boundary = build / "glm-256-runner/test-upper-boundary"
    sources = (sdk / "lib", build / "glm-hpt", boundary, build / "glm-256-runner/complete/deploy", boundary,
               build / "glm-hpt/fleurs-cantonese-fixtures/00", boundary / "reference/00")
    files = []
    verified = set()
    for index, ((destination, expected), source) in enumerate(zip(checks, sources, strict=True)):
        for name, digest in expected.items():
            if index == 0:
                platform = "hexagon-v73/unsigned" if name == "libQnnHtpV73Skel.so" else "aarch64-android"
                path = source / platform / name
            else:
                path = source / name
            path = path.resolve(strict=True)
            identity = (path, digest)
            if identity not in verified:
                check_file(path, digest)
                verified.add(identity)
            files.append(dict(source=str(path), device_path=str(PurePosixPath(destination) / name),
                              bytes=path.stat().st_size, sha256=digest, executable=index in (2, 4)))
    if len({entry["device_path"] for entry in files}) != len(files):
        raise ValueError("Staging inventory has overlapping destination paths")
    return dict(files=files, payload_bytes=sum(entry["bytes"] for entry in files))


def staging_targets(root, inventory):
    if not re.fullmatch(r"/data/local/tmp/pv-glm-pair(?:-[a-z0-9-]+)?", root):
        raise ValueError("Use an isolated /data/local/tmp/pv-glm-pair[-suffix] staging directory")
    for entry in inventory["files"]:
        relative = PurePosixPath(entry["device_path"]).relative_to(root)
        if not relative.parts or ".." in relative.parts:
            raise ValueError("Staging targets must be inside the isolated directory")


@contextmanager
def staged(adb, root, inventory, status_path, reusable):
    files = inventory["files"]
    unique = {entry["sha256"]: entry["bytes"] for entry in files}
    output, _ = run_shell(adb, ["df", "-k", "/data/local/tmp"])
    available = int(output.splitlines()[-1].split()[3]) * 1024
    required = sum(unique.values())
    if available <= inventory["payload_bytes"]:
        raise ValueError(f"Device staging may require {inventory['payload_bytes']} payload bytes, with only {available} available")

    run_shell(adb, ["mkdir", root])
    status = dict(directory=root, available_bytes_before=available, unique_payload_bytes=required,
                  uploaded=0, copied_from_device=0, linked=0, duplicate_copies=0, cleaned=False)
    try:
        first_path = {}
        parents = sorted({str(PurePosixPath(entry["device_path"]).parent) for entry in files})
        run_shell(adb, ["mkdir", "-p", *parents])
        for entry in files:
            path = entry["device_path"]
            digest = entry["sha256"]
            if digest in first_path:
                if "hardlink_error" not in status:
                    try:
                        run_shell(adb, ["ln", first_path[digest], path])
                    except subprocess.CalledProcessError as error:
                        status["hardlink_error"] = (error.stderr or error.stdout or str(error)).strip()
                    else:
                        status["linked"] += 1
                        continue
                run_shell(adb, ["cp", "-L", first_path[digest], path], timeout=90)
                status["duplicate_copies"] += 1
            else:
                if digest in reusable:
                    run_shell(adb, ["cp", "-L", reusable[digest], path], timeout=90)
                    status["copied_from_device"] += 1
                else:
                    subprocess.run([*adb, "push", entry["source"], path], check=True, timeout=600)
                    status["uploaded"] += 1
                first_path[digest] = path
        run_shell(adb, ["chmod", "755", *(entry["device_path"] for entry in files if entry["executable"])])
        yield
    finally:
        try:
            run_shell(adb, ["rm", "-rf", root])
            run_shell(adb, ["test", "!", "-e", root])
            status["cleaned"] = True
        finally:
            status_path.write_text(json.dumps(status, indent=2)+"\n", encoding="utf-8")


def audit_case(case, log):
    raw = read_log(log)
    indexed = [tuple(map(int, row)) for row in raw["token"]]
    tokens = [token for _, token in indexed]
    if indexed != list(enumerate(tokens)):
        raise ValueError(f"Nonsequential output tokens: {log}")
    (stop,), = raw["stop"]
    validate_tape(case["name"], "HTP", tokens, stop, case["prompt_tokens"],
                  slots=case["slots"], max_new_tokens=case["requested"])
    (steps,), = raw["profile_decoder_steps"]
    (last,), = raw["profile_last_decoder_position"]
    expected_steps = case["prompt_tokens"] + len(tokens) - 1
    if int(steps) != expected_steps or int(last) != expected_steps - 1:
        raise ValueError(f"Decoder step count or last position differs: {log}")
    timing = {}
    for name in ("audio_ms", "prefill_ms", *(f"profile_{field}" for field in PROFILE)):
        (value,), = raw[name]
        timing[name] = float(value)
        if not math.isfinite(timing[name]) or timing[name] <= 0:
            raise ValueError(f"Invalid profiling sample: {log}/{name}")
    return dict(tokens=tokens, stop=stop, decoder_steps=int(steps), last_decoder_position=int(last),
                exact_reference=case["reference_tokens"] == tokens and case["reference_stop"] == stop,
                timings=timing)


def run_case(adb, case, log):
    invocation = shlex.join(case["command"])
    log.write_text(invocation+"\n", encoding="utf-8")
    try:
        result = subprocess.run([*adb, "shell", invocation], capture_output=True, timeout=105)
    except subprocess.TimeoutExpired as error:
        with log.open("ab") as stream:
            stream.write((error.stdout or b"")+b"\n"+(error.stderr or b""))
        return dict(error="ADB command timed out")
    stdout, stderr = (output.decode("utf-8", errors="replace") for output in (result.stdout, result.stderr))
    with log.open("a", encoding="utf-8") as stream:
        stream.write(stdout)
    if stderr:
        log.with_suffix(".stderr.log").write_text(stderr, encoding="utf-8")
    outcome = dict(exit_code=result.returncode)
    if "expected_error" in case:
        if result.returncode == 1 and (stdout+stderr).strip() == case["expected_error"]:
            return dict(**outcome, exact_reference=True)
        return dict(**outcome, error="128-slot runner did not reject the oversized prompt as expected")
    if result.returncode:
        return dict(**outcome, error="Runner exited unsuccessfully")
    try:
        return dict(**outcome, **audit_case(case, log))
    except ValueError as error:
        return dict(**outcome, error=str(error))


def run_trial(adb, cases, checks, output, firmware):
    for directory, expected in checks:
        verify_files(adb, directory, expected)
    thermal = "dumpsys thermalservice | grep -m1 'Thermal Status:'; cmd battery get -f temp"
    results = {}
    receipt = dict(android_build_fingerprint=firmware, cases=results)
    receipt_path = output / "results.json"
    for case in cases:
        before, _ = run_shell(adb, ["sh", "-c", thermal])
        log = output / (case["name"] + ".log")
        outcome = run_case(adb, case, log)
        results[case["name"]] = dict(**outcome, thermal_before=before.strip())
        receipt_path.write_text(json.dumps(receipt, indent=2)+"\n", encoding="utf-8")
        after, _ = run_shell(adb, ["sh", "-c", thermal])
        results[case["name"]]["thermal_after"] = after.strip()
        receipt_path.write_text(json.dumps(receipt, indent=2)+"\n", encoding="utf-8")
    full = results["cantonese-256"]
    old = results["cantonese-128"]
    upper_cap, upper_limit = (results[name] for name in ("upper-capacity", "upper-limit"))
    comparison = dict(cantonese_128_reproduced=old.get("exact_reference", False),
                      cantonese_256_preserved_128_prefix="tokens" in old and "tokens" in full
                      and full["tokens"][:len(old["tokens"])] == old["tokens"],
                      cantonese_256_finished_with_eos=full.get("stop") == "eos",
                      upper_distinct_stop_same_token=(upper_cap.get("stop"), upper_limit.get("stop")) == ("capacity", "limit")
                      and upper_cap["tokens"] == upper_limit["tokens"],
                      all_cases_match=all(row.get("exact_reference", False) for row in results.values()))
    receipt["comparison"] = comparison
    receipt_path.write_text(json.dumps(receipt, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(comparison, indent=2))
    return 0 if comparison["all_cases_match"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    fields = ("runtime", "bundle-128", "bundle-256", "runner-128", "runner-256", "cantonese", "upper")
    for field in fields:
        parser.add_argument(f"--{field}", required=True, help="absolute device path")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--host-build", type=Path, help="verify local assets in the existing research build layout")
    parser.add_argument("--qairt-sdk", type=Path, help="QAIRT SDK root for the local asset inventory")
    parser.add_argument("--run", action="store_true", help="verify the staged paths and run on EasyTier")
    parser.add_argument("--stage-root", help="create and clean an isolated device directory during --run")
    parser.add_argument("--reuse-runtime", help="existing device runtime to verify and copy into the isolated directory")
    parser.add_argument("--reuse-bundle-128", help="existing 128-slot device bundle to verify and copy")
    args = parser.parse_args()
    if any(not PurePosixPath(getattr(args, field.replace("-", "_"))).is_absolute() for field in fields):
        parser.error("Use absolute device paths")
    if bool(args.host_build) != bool(args.qairt_sdk) or (args.run and bool(args.host_build) != bool(args.stage_root)):
        parser.error("Use --host-build and --qairt-sdk together. For --run, supply both with --stage-root")
    if args.stage_root and not args.run:
        parser.error("--stage-root requires --run")
    for source in (args.reuse_runtime, args.reuse_bundle_128):
        if source and (not args.stage_root or not PurePosixPath(source).is_absolute()
                       or ".." in PurePosixPath(source).parts or PurePosixPath(source).is_relative_to(args.stage_root)):
            parser.error("Device reuse requires an absolute source outside --stage-root")
    cases, checks = plan(args)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "plan.json").write_text(json.dumps(dict(cases=cases, asset_checks=checks), indent=2)+"\n",
                                          encoding="utf-8")
    if args.host_build:
        inventory = staging_inventory(args.host_build, args.qairt_sdk, checks)
        if args.stage_root:
            staging_targets(args.stage_root, inventory)
        (args.output / "staging.json").write_text(json.dumps(inventory, indent=2)+"\n", encoding="utf-8")
    if not args.run:
        print("Plan saved without contacting the device")
        return
    adb = ["adb", "-s", "10.144.0.2:5555"]
    if any(run_shell(adb, ["getprop", prop])[0].strip() != expected for prop, expected in (
            ("ro.product.device", "onyx"), ("ro.soc.model", "SM8735"))):
        raise ValueError("Expected the frozen onyx device")
    firmware = run_shell(adb, ["getprop", "ro.build.fingerprint"])[0].strip()
    reusable = {}
    for source, (_, expected) in zip((args.reuse_runtime, args.reuse_bundle_128), checks[:2], strict=True):
        if source:
            verify_files(adb, source, expected)
            reusable.update({digest: str(PurePosixPath(source) / name) for name, digest in expected.items()})
    staging = (staged(adb, args.stage_root, inventory, args.output / "staging-status.json", reusable)
               if args.stage_root else nullcontext())
    with staging:
        return run_trial(adb, cases, checks, args.output, firmware)


if __name__ == "__main__":
    raise SystemExit(main())
