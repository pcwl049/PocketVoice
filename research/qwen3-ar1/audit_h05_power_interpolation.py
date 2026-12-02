"""Recheck the H05 AB/BA battery results under three integration conventions."""
import argparse
import importlib.util
import json
from pathlib import Path
import statistics


def calculate(run, verifier):
    spec = importlib.util.spec_from_file_location("paired", verifier)
    paired = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(paired)
    report = paired.summarize(run)
    legs = []
    for i, leg in enumerate(report["legs"]):
        directory = run / f"{i}-{leg['arm']}"
        samples = [tuple(map(int, line.split("\t")[:3]))
                   for line in (directory/"battery.tsv").read_text().splitlines()]
        begin, end = leg["window_ms"]
        power = [(stamp, current*voltage/1e12) for stamp, current, voltage in samples]
        left = right = 0.
        gaps = []
        for (a, wa), (b, wb) in zip(power, power[1:], strict=False):
            gaps.append(b-a)
            width = max(0, min(end, b)-max(begin, a))/1000
            left += width * wa
            right += width * wb
        audio = leg["requests"] * report["artifact"]["audio_seconds"]
        energy = dict(left_hold=left/audio, linear=leg["joules_per_audio_second"], right_hold=right/audio)
        legs.append(dict(mode=leg["arm"], energy_J_per_audio_second=energy, samples=len(samples),
                         current_values=len({row[1] for row in samples}), gap_ms=[min(gaps), max(gaps)],
                         cpu_s=leg["cpu_user_system_s_bracket"], temp_tenths_c=leg["temp_tenths_c_start_end"],
                         request_median_ms=statistics.median(leg["response_ms"])))
    results = []
    for pair in (legs[:2], legs[2:]):
        a = next(x for x in pair if x["mode"]=="poll")
        b = next(x for x in pair if x["mode"]=="no-poll")
        method = a["energy_J_per_audio_second"]
        results.append(dict(order=[x["mode"] for x in pair],
                            poll_minus_no_poll_J_per_audio_second={
                                key: method[key]-b["energy_J_per_audio_second"][key] for key in method},
                            poll_minus_no_poll_CPU_s=a["cpu_s"]-b["cpu_s"],
                            poll_minus_no_poll_request_median_ms=a["request_median_ms"]-b["request_median_ms"]))
    return dict(apk_sha256=report["artifact"]["apk_sha256"], legs=legs, pairs=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("paired_verifier", type=Path)
    args = parser.parse_args()
    print(json.dumps(calculate(args.run, args.paired_verifier), indent=2))
