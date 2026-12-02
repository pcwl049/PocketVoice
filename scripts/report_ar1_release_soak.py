"""Verify a foreground soak receipt and summarize its measured resources."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import statistics

from verify_ar1_release_soak import PACKAGE, read_json


def measure(run, short, cpu_hz):
    summary = read_json(run / "summary.json")
    artifact = read_json(run / "artifact.json")
    short_artifact = read_json(short / "artifact.json")
    short_receipt = read_json(short / "receipts.json")
    if not (short_receipt["pass"] and f"/{PACKAGE}-" in short_artifact["device_apk"]
            and artifact["device"] == short_artifact["device"]
            and artifact["apk_sha256"] == artifact["installed_apk_sha256"] == short_artifact["sha256"]
            and artifact["source_short_test"] == short.name
            and summary["graceful_stop"] and "failure" not in summary
            and not summary.get("cleanup_errors")
            and summary["end_request_at_s"] >= 1800):
        raise ValueError("APK provenance, duration, STOP or cleanup did not pass")
    rows = [json.loads(line) for line in (run / "responses.jsonl").read_text(encoding="utf-8").splitlines()]
    if len(rows) != summary["requests"] or len(rows) < 2 or rows[-1]["elapsed_s"] != summary["end_request_at_s"]:
        raise ValueError("The request tape and lifecycle summary disagree")
    recorded = "final_request_started_at_s" in summary
    previous_end = 0
    for row in rows:
        end, latency = row["elapsed_s"], row["response_ms"]
        if ("request_at_s" in row) != recorded:
            raise ValueError("Missing or inconsistent request start evidence")
        # Older runners sampled latency just after end, giving a lower bound on start.
        start = row.get("request_at_s", end - latency / 1000)
        if not (previous_end <= start < end and math.isfinite(end) and latency > 0):
            raise ValueError("Invalid request interval")
        if recorded and not math.isclose((end - start) * 1000, latency, abs_tol=0.001):
            raise ValueError("Request start and latency disagree")
        previous_end = end
    if ((recorded and summary["final_request_started_at_s"] != start)
            or start < 1800 or not end <= summary["stop_request_at_s"] < math.inf
            or not 0 <= summary["stop_confirmation_ms"] <= 30_000):
        raise ValueError("The final request or STOP missed its acceptance window")
    if len({(row["text"], row["segment"]) for row in rows}) != 1:
        raise ValueError("Recognition changed during the soak")
    baseline, = [r for r in short_receipt["receipts"] if r.get("case") == "baseline"]
    if baseline["text"] != rows[0]["text"]:
        raise ValueError("Recognition differs from the same-APK short test")
    stop_log = (run / "stop.log").read_text(encoding="utf-8")
    if not all(marker in stop_log for marker in ("Engine thread stopped", "PocketVoice foreground service stopped")):
        raise ValueError("Missing normal engine or service STOP evidence")
    text = rows[0]["text"].encode("utf-8")
    response_fixture = str(len(text)).encode("ascii") + b"\n" + text + b"\n"
    if hashlib.sha256(response_fixture).hexdigest() != artifact["response_sha256"]:
        raise ValueError("Observed text does not match the confirmed response fixture")
    latencies = [row["response_ms"] for row in rows]
    thermal = [tuple(map(int, re.findall(r"-?\d+", row["thermal"]))) for row in rows]
    states, temperatures = zip(*thermal, strict=True)
    report = dict(apk_sha256=artifact["apk_sha256"], requests=len(rows), end_s=rows[-1]["elapsed_s"],
                  final_request_start_lower_bound_s=start, request_start_recorded=recorded,
                  stop_confirmation_ms=summary["stop_confirmation_ms"], pid=summary["pid"],
                  latency_ms_p50=statistics.median(latencies),
                  latency_ms_p95=statistics.quantiles(latencies, n=100, method="inclusive")[94],
                  thermal_states=sorted(set(states)), battery_c_min_max=[min(temperatures)/10, max(temperatures)/10])

    samples = []
    snapshots = sorted(run.glob("resources-*.txt"), key=lambda path:
                       0 if path.stem == "resources-near-start" else int(path.stem.removeprefix("resources-")))
    for path in snapshots:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        stat, = [line for line in lines if re.match(r"^\d+ \(", line)]
        pid = int(stat.split()[0])
        fields = stat.rsplit(")", 1)[1].split()
        if pid != summary["pid"] or int(fields[19]) != summary["process_start_ticks"]:
            raise ValueError(f"Resource sample has different process identity: {path}")
        def number(label):
            raw, = [line.split(":", 1)[1].strip().split()[0] for line in lines
                    if line.strip().lower().startswith(label.lower() + ":")]
            return int(raw)
        samples.append(dict(file=path.name, rss_hwm_kib=number("VmHWM"), pss_kib=number("Pss"),
                            user_ticks=int(fields[11]), system_ticks=int(fields[12]), battery_percent=number("level"),
                            battery_status=number("status"), charge_uah=number("Charge counter"),
                            voltage_mv=number("voltage")))
    if samples:
        report["resources"] = dict(samples=samples, rss_hwm_kib=max(s["rss_hwm_kib"] for s in samples),
                                   sampled_max_pss_kib=max(s["pss_kib"] for s in samples))
    if len(samples) > 1:
        first, last = samples[0], samples[-1]
        report["resources"].update(
            cpu_user_sampled_s=(last["user_ticks"]-first["user_ticks"])/cpu_hz,
            cpu_system_sampled_s=(last["system_ticks"]-first["system_ticks"])/cpu_hz,
            battery_percent_start_end=[first["battery_percent"],last["battery_percent"]],
            charge_uah_start_end=[first["charge_uah"],last["charge_uah"]])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("short", type=Path)
    parser.add_argument("--cpu-hz", type=int, required=True)
    args = parser.parse_args()
    if args.cpu_hz < 1:
        parser.error("CPU clock ticks must be positive")
    print(json.dumps(measure(args.run, args.short, args.cpu_hz), indent=2))


if __name__ == "__main__":
    main()
