"""Run and audit a long/short/long GLM request sequence in one HTP process."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import time

from audit_glm_chain import CONTEXT_SLOTS, KV_CODES_PER_SLOT, audit_case


def read_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("study", "matrix", "runner", "output"):
        cli.add_argument(f"--{arg}", type=Path, required=True)
    for arg in ("device", "runtime", "bundle"):
        cli.add_argument(f"--{arg}", required=True)
    args = cli.parse_args()
    phone = ["adb", "-s", args.device]
    remote = f"/data/local/tmp/pv-glm-reset-{time.time_ns()}"

    def adb(*argv, timeout=55):
        result = subprocess.run([*phone, *argv], capture_output=True, text=True, encoding="utf8",
                                errors="replace", timeout=timeout)
        if result.returncode:
            raise RuntimeError(f"ADB {argv[0]} failed: {result.stdout[-1800:]} {result.stderr[-1800:]}")
        return result.stdout.strip()

    def shell(argv, timeout=55):
        return adb("shell", shlex.join(argv), timeout=timeout)

    def thermal():
        raw = adb("shell", "dumpsys thermalservice | grep -m1 'Thermal Status:'; cmd battery get -f temp")
        level, temp = map(int, re.findall(r"\d+", raw))
        if level >= 2 or temp >= 420:
            raise RuntimeError(f"Device thermal guard: {raw}")
        return [level, temp]

    if adb("shell", "getprop ro.product.device; getprop ro.soc.model").split() != ["onyx", "SM8735"]:
        raise RuntimeError("Expected the onyx EasyTier device")
    if adb("shell", "pm path com.stt.mobile.ar1validation; pidof qwen3-ar1-06 qwen3-ar1-17 qwen3-ar1-17-256 glm-reset; true"):
        raise RuntimeError("A validation workload is already present")
    before = thermal()
    rows = {row["id"]: row for row in read_json(args.study / "phone/results.json")["cases"]}
    args.output.mkdir(parents=True)
    cases, files, directories, requests = {}, [], set(), []
    matrix = read_json(args.matrix / "matrix.json")
    if set(matrix) != {*(f"{i:02d}" for i in range(7)), "head"}:
        raise ValueError("Incomplete shared Context matrix")

    def stage(local, relative, expected=None):
        target = f"{remote}/{relative}"
        files.append(target)
        adb("push", str(local), target, timeout=210)
        local_sha = expected or digest(local)
        if shell(["sha256sum", target], timeout=100).split()[0] != local_sha:
            raise RuntimeError(f"Transfer differs from frozen input: {relative}")
        return local_sha

    shell(["mkdir", remote])
    try:
        stage(args.runner, "glm-reset")
        shell(["chmod", "755", f"{remote}/glm-reset"])
        for part, item in matrix.items():
            name = f"shared-block-{part}.bin"
            stage(args.matrix / part / name, name, item["sha256"])
            print(f"Verified shared Context {part}", flush=True)
        for tag, clip, plan in (
            ("a1", "01312", {5: 59246, 9: 10, 14: 10}),
            ("b", "00092", {5: 59246, 7: 10}),
            ("a2", "01312", {5: 59246, 9: 10, 14: 10}),
        ):
            case = rows[clip]
            tokens, stop = case["output_tokens"], case["stop"]
            tape_path = args.output / f"{tag}.tape"
            tape_path.write_text("".join(f"token,{i},{token}\n" for i, token in enumerate(tokens))
                                 + f"stop,{stop}\n", encoding="ascii", newline="\n")
            plan_path = args.output / f"{tag}.plan"
            plan_path.write_text("".join(f"{i} {token}\n" for i, token in plan.items()),
                                 encoding="ascii", newline="\n")
            fixture = f"fixture-{clip}"
            if fixture not in directories:
                shell(["mkdir", f"{remote}/{fixture}"])
                directories.add(fixture)
                for name in ("prompt.i32", "input_features.f32"):
                    stage(args.study / "mobile-fixtures" / case["name"] / name, f"{fixture}/{name}")
            hashes = {str(path.name): stage(path, path.name) for path in (tape_path, plan_path)}
            requests.append(f"{tag} {remote}/{fixture} {case['tokens']} 32 "
                            f"{remote}/{tape_path.name} {remote}/{plan_path.name}\n")
            cases[tag] = dict(pass_exact=True, returncode=0, tokens=len(tokens), width=4, stop=stop,
                              candidate_plan=plan, sha256=hashes)
        request_file = args.output / "requests.txt"
        request_file.write_text("".join(requests), encoding="ascii", newline="\n")
        stage(request_file, request_file.name)
        thermal()
        invoke = ["env", f"LD_LIBRARY_PATH={args.runtime}", f"ADSP_LIBRARY_PATH={args.runtime}", "QWEN_HTP_SHARED_IO=1",
                  "timeout", "120", f"{remote}/glm-reset", args.runtime, args.bundle, remote,
                  f"{remote}/{request_file.name}"]
        run = subprocess.run([*phone, "shell", shlex.join(invoke)], capture_output=True, text=True,
                             encoding="utf8", errors="replace", timeout=140)
        (args.output / "process.log").write_text(run.stdout + run.stderr, encoding="utf8")
        if run.returncode:
            raise RuntimeError(f"GLM reset runner returned {run.returncode}")
        common, separator, body = run.stdout.partition("request_begin,")
        if not separator or common.count("context_layout,shared") != 1 or common.count("shared_decoder,") != 7:
            raise ValueError("Expected one shared graph initialization")
        sections = re.split(r"^request_begin,", separator + body, flags=re.M)[1:]
        if len(sections) != len(cases) or "request_total,3" not in sections[-1]:
            raise ValueError("Incomplete single-process request sequence")
        checked = CONTEXT_SLOTS * KV_CODES_PER_SLOT
        reports = {}
        for index, (tag, segment) in enumerate(zip(cases, sections, strict=True)):
            header, *records = segment.splitlines()
            if header.split(",")[:2] != [str(index), tag]:
                raise ValueError("Unexpected request order")
            reset, = [line.split(",") for line in records if line.startswith("request_reset,")]
            _, reset_index, dirty, codes = reset
            if int(reset_index) != index or int(codes) != checked or (index > 0 and int(dirty) == 0):
                raise ValueError("Missing full reset of previous request's live KV")
            if records.count(f"request_end,{index},{tag},0") != 1:
                raise ValueError("Missing successful request end")
            (args.output / f"{tag}.log").write_text(common + "\n".join(records) + "\n", encoding="utf8")
            reports[tag] = dict(reset_dirty_codes=int(dirty), reset_checked_codes=int(codes),
                                **audit_case(args.output, tag, cases[tag], shared=True))
        summary = dict(device=args.device, cases=reports, thermal_before=before, thermal_after=thermal())
        (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")
        print(json.dumps(summary, indent=2), flush=True)
    finally:
        if files:
            shell(["rm", "-f", *files])
        shell(["rmdir", *(f"{remote}/{folder}" for folder in sorted(directories)), remote])


if __name__ == "__main__":
    main()
