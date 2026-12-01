"""Measure paired GLM cold-process and Decoder/Head reuse requests on onyx."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import statistics
import subprocess
import time

from profile_glm_ascend import read_json, summarize


# The warm arm uses a separate, fixed request before the measured WAV.
PRELOAD = "01162"
PLAN = (
    ("00092", "AB"), ("00077", "BA"), ("01312", "AB"),
    ("01312", "BA"), ("00077", "AB"), ("00092", "BA"),
)
FIELDS = ("first_token_ms", "request_ms", "decoder_setup_ms", "decode_ms", "audio_ms", "prefill_ms")


def case_from_log(log, sample):
    tape = [(int(i), int(token)) for i, token in re.findall(r"^token,(\d+),(\d+)$", log, re.M)]
    if tape != list(enumerate(sample["output_tokens"])) or re.findall(r"^stop,(\w+)$", log, re.M) != [sample["stop"]]:
        raise ValueError(f"Output differed from frozen tape: {sample['id']}")
    timers = {}
    for key in (*FIELDS, "cpu_ms", "peak_rss_kib"):
        name = f"profile_{key}" if key not in ("audio_ms", "prefill_ms") else key
        value, = map(float, re.findall(rf"^{name},([0-9.eE+-]+)$", log, re.M))
        if not 0 < value < float("inf"):
            raise ValueError(f"Invalid timing: {key}")
        timers[key] = value
    if not (timers["audio_ms"] + timers["prefill_ms"] <= timers["first_token_ms"] <= timers["request_ms"]
            and timers["decode_ms"] <= timers["request_ms"]):
        raise ValueError("Unexpected stage timing order")
    return dict(id=sample["id"], language=sample["language"], stop=sample["stop"], tokens=len(tape), **timers)


def summarize_pairs(pairs):
    if len(pairs) != len(PLAN):
        return {}
    stats = {arm: summarize([row[arm] for row in pairs], FIELDS) for arm in "AB"}
    result = {}
    for key in FIELDS:
        cold = stats["A"]["measures"][key]
        warm = stats["B"]["measures"][key]
        changes = [100 * (row["B"][key] / row["A"][key] - 1) for row in pairs]
        result[key] = dict(cold=cold, warm=warm, paired_median_change_pct=statistics.median(changes),
                           paired_order_median_change_pct={
                               order: statistics.median(delta for pair, delta in zip(pairs, changes, strict=True)
                                                        if pair["order"] == order) for order in ("AB", "BA")})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("study", "runner", "output"):
        parser.add_argument(f"--{arg}", required=True, type=Path)
    for arg in ("device", "bundle", "runtime"):
        parser.add_argument(f"--{arg}", required=True)
    args = parser.parse_args()
    phone = ("adb", "-s", args.device)
    remote = f"/data/local/tmp/pv-glm-reuse-pair-{time.time_ns()}"

    def adb(*argv, timeout=75):
        result = subprocess.run([*phone, *argv], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
        if result.returncode:
            raise RuntimeError(f"ADB command failed: {result.stdout[-1200:]} {result.stderr[-1200:]}")
        return result.stdout.strip()

    def shell(*argv):
        return adb("shell", shlex.join(argv))

    def thermal():
        raw = adb("shell", "dumpsys thermalservice | grep -m1 'Thermal Status:'; cmd battery get -f temp")
        state, temperature = map(int, re.findall(r"\d+", raw))
        if state >= 2 or temperature >= 420:
            raise RuntimeError(f"Thermal guard: {raw}")
        return [state, temperature]

    if adb("shell", "getprop ro.product.device; getprop ro.soc.model").split() != ["onyx", "SM8735"]:
        raise RuntimeError("Expected onyx over EasyTier")
    if adb("shell", "pm path com.stt.mobile.ar1validation; pidof glm-ar1 glm-reset glm-reuse-pair; true"):
        raise RuntimeError("Another validation workload is active")
    thermal()
    baseline = read_json(args.study / "phone/results.json")
    samples = {row["id"]: row for row in baseline["cases"]}
    args.output.mkdir(parents=True)
    files, folders, pairs = [], [], []

    def push(path, name):
        target = f"{remote}/{name}"
        files.append(target)
        adb("push", str(path), target)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if shell("sha256sum", target).split()[0] != digest:
            raise RuntimeError(f"Unexpected device file: {name}")
        return digest

    def request(clip):
        return [f"{remote}/{clip}", str(samples[clip]["tokens"]), "32"]

    shell("mkdir", remote)
    try:
        runner_digest = push(args.runner, "glm-reuse-pair")
        shell("chmod", "755", f"{remote}/glm-reuse-pair")
        for clip in sorted({PRELOAD, *(clip for clip, _ in PLAN)}):
            folder = f"{remote}/{clip}"
            shell("mkdir", folder)
            folders.append(folder)
            for file in ("prompt.i32", "input_features.f32"):
                push(args.study / "mobile-fixtures" / samples[clip]["name"] / file, f"{clip}/{file}")
        prefix = ["env", f"LD_LIBRARY_PATH={args.runtime}", f"ADSP_LIBRARY_PATH={args.runtime}",
                  "QWEN_HTP_SHARED_IO=1", "QWEN_HTP_PERFORMANCE=nominal", "PV_GLM_PROFILE=1",
                  f"PV_GLM_DECODER_OVERRIDE={args.bundle}/prompt-calibration",
                  "timeout", "60", f"{remote}/glm-reuse-pair", args.runtime, args.bundle]
        for index, (clip, order) in enumerate(PLAN):
            pair = {"id": clip, "order": order}
            for arm in order:
                before = thermal()
                warm = arm == "B"
                invocation = shlex.join([*prefix, *(request(PRELOAD) if warm else ()), *request(clip)])
                stdout = adb("shell", invocation)
                (args.output / f"{index}-{arm}.log").write_text(invocation + "\n" + stdout + "\n", encoding="utf8")
                if warm:
                    empty, preload, measured = re.split(r"^request_begin,", stdout, flags=re.M)
                    if (empty or not preload.startswith(f"0,{samples[PRELOAD]['tokens']}\n")
                            or not measured.startswith(f"1,{samples[clip]['tokens']}\n")
                            or not preload.endswith("request_end,0\n") or not measured.endswith("request_end,1")):
                        raise ValueError("Unexpected warm request order")
                    preload_profile = case_from_log(preload, samples[PRELOAD])
                else:
                    measured, preload_profile = stdout, None
                    if "request_begin," in measured:
                        raise ValueError("Cold arm reused an earlier request")
                pair[arm] = dict(case_from_log(measured, samples[clip]), preload=preload_profile,
                                 thermal_before=before, thermal_after=thermal())
            pairs.append(pair)
            result = dict(runner_sha256=runner_digest, reference_runner_sha256=baseline["runner_sha256"],
                          device=args.device, preload=PRELOAD, planned=len(PLAN), pairs=pairs,
                          metrics=summarize_pairs(pairs))
            (args.output / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
            print(f"{len(pairs)}/{len(PLAN)} {clip} {order}: {pair['A']['request_ms']:.1f} ms -> "
                  f"{pair['B']['request_ms']:.1f} ms", flush=True)
    finally:
        if files:
            shell("rm", "-f", *files)
        shell("rmdir", *folders, remote)


if __name__ == "__main__":
    main()
