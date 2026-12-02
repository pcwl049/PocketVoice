"""Plan or run the frozen GLM 128/256-slot comparison using staged device files."""
import argparse
import json
import math
from pathlib import Path, PurePosixPath
import shlex
from subprocess import CalledProcessError

from profile_glm_ascend import PROFILE, read_log
from score_glm_ascend import read, validate_tape
from verify_glm_bundle import asset_groups, run_shell, verify_files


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
        ("upper-capacity", 256, upper["prompt_tokens"], 4, args.upper, upper["bf16"]),
        ("upper-limit", 256, upper["prompt_tokens"], 1, args.upper, {**upper["bf16"], "stop": "limit"}),
    )
    prefix = ["env", "-u", "PV_GLM_AUDIO_REFERENCE", "-u", "PV_GLM_TRACE", "-u", "PV_GLM_TRACE_TOKEN",
              "-u", "PV_GLM_DECODER_OVERRIDE", f"LD_LIBRARY_PATH={args.runtime}", f"ADSP_LIBRARY_PATH={args.runtime}",
              "QWEN_HTP_SHARED_IO=1", "QWEN_HTP_PERFORMANCE=nominal", "PV_GLM_PROFILE=1"]
    rows = []
    for name, slots, prompt, requested, fixture, reference in cases:
        validate_tape(name, "frozen BF16", reference["tokens"], reference["stop"], prompt,
                      slots=slots, max_new_tokens=requested)
        override = [f"PV_GLM_DECODER_OVERRIDE={bundles[128]}/prompt-calibration"] if slots == 128 else []
        command = [*prefix, *override, "timeout", "95", runners[slots], args.runtime, bundles[slots], fixture,
                   str(prompt), str(requested)]
        rows.append(dict(name=name, slots=slots, prompt_tokens=prompt, requested=requested, command=command,
                         reference_tokens=reference["tokens"], reference_stop=reference["stop"]))
    checks = [(args.runtime, asset_groups(manifests[128], False)["runtime"])]
    if manifests[128]["runtime"] != manifests[256]["runtime"]:
        raise ValueError("The capacity candidates use different frozen runtimes")
    for slots in (128, 256):
        checks.append((bundles[slots], asset_groups(manifests[slots], False)["bundle"]))
        runner = PurePosixPath(runners[slots])
        checks.append((str(runner.parent), {runner.name: upper["android_profile_runners"][str(slots)]}))
    checks.extend(((args.cantonese, cantonese["inputs"]), (args.upper, upper["inputs"])))
    return rows, checks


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    fields = ("runtime", "bundle-128", "bundle-256", "runner-128", "runner-256", "cantonese", "upper")
    for field in fields:
        parser.add_argument(f"--{field}", required=True, help="pre-staged absolute device path")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--run", action="store_true", help="verify the staged paths and run on EasyTier")
    args = parser.parse_args()
    if any(not PurePosixPath(getattr(args, field.replace("-", "_"))).is_absolute() for field in fields):
        parser.error("Use absolute device paths")
    cases, checks = plan(args)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "plan.json").write_text(json.dumps(dict(cases=cases, asset_checks=checks), indent=2)+"\n",
                                          encoding="utf-8")
    if not args.run:
        print("Plan saved without contacting the device")
        return
    adb = ["adb", "-s", "10.144.0.2:5555"]
    if any(run_shell(adb, ["getprop", prop])[0].strip() != expected for prop, expected in (
            ("ro.product.device", "onyx"), ("ro.soc.model", "SM8735"))):
        raise ValueError("Expected the frozen onyx device")
    firmware = run_shell(adb, ["getprop", "ro.build.fingerprint"])[0].strip()
    for directory, expected in checks:
        verify_files(adb, directory, expected)
    thermal = "dumpsys thermalservice | grep -m1 'Thermal Status:'; cmd battery get -f temp"
    results = {}
    for case in cases:
        before, _ = run_shell(adb, ["sh", "-c", thermal])
        log = args.output / (case["name"] + ".log")
        try:
            text, invocation = run_shell(adb, case["command"], timeout=105)
        except CalledProcessError as error:
            log.write_text(shlex.join(case["command"])+"\n"+(error.stdout or "")+"\n"+(error.stderr or ""),
                           encoding="utf-8")
            raise
        log.write_text(invocation+"\n"+text, encoding="utf-8")
        after, _ = run_shell(adb, ["sh", "-c", thermal])
        results[case["name"]] = dict(**audit_case(case, log), thermal_before=before.strip(), thermal_after=after.strip())
    full = results["cantonese-256"]
    old = results["cantonese-128"]
    upper_cap, upper_limit = (results[name] for name in ("upper-capacity", "upper-limit"))
    comparison = dict(cantonese_128_reproduced=old["exact_reference"],
                      cantonese_256_preserved_128_prefix=full["tokens"][:len(old["tokens"])] == old["tokens"],
                      cantonese_256_finished_with_eos=full["stop"] == "eos",
                      upper_distinct_stop_same_token=(upper_cap["stop"], upper_limit["stop"]) == ("capacity", "limit")
                      and upper_cap["tokens"] == upper_limit["tokens"])
    receipt = dict(android_build_fingerprint=firmware, cases=results, comparison=comparison)
    (args.output / "results.json").write_text(json.dumps(receipt, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(comparison, indent=2))


if __name__ == "__main__":
    main()
