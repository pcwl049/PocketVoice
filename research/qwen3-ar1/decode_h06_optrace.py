"""Decode four device execution logs with their matching QAIRT HTP schematics."""
import argparse
import csv
import hashlib
import statistics
import json
from pathlib import Path
import subprocess


def summarize(folder, events, graph, log):
    with events.open(encoding="utf-8-sig", newline="") as source:
        rows = [row for row in csv.reader(source) if len(row) == 7 and row[1] == "EXECUTE" and row[5] == "ROOT"]
    net = [r for r in rows if r[4] == "NETRUN"]
    times = [r for r in rows if r[6] == "Accelerator (execute excluding wait) time"]
    if (len(net) != 14 or any(r[6] != "Graph 0: " + graph for r in net)
            or [r[0] for r in net] != [r[0] for r in times] or any(r[3] != "US" for r in times)):
        raise ValueError("Expected fourteen profiled executions of the selected AR1 graph")
    us = [int(r[2]) for r in times]
    qhas = json.loads((folder/"chrometrace_qnn_htp_analysis_summary.json").read_text(encoding="utf-8"))
    core, = qhas["data"]["htp_overall_summary"]["data"]
    if core["htp"] != 0 or core["total_dram_read"] + core["total_dram_write"] != core["total_dram"]:
        raise ValueError("Unexpected QHAS core traffic summary")
    if core["graph_execute_us"] != us[0]:
        raise ValueError("QHAS timing does not match the first profiled execution")
    counters = {}
    for event in json.loads((folder/"chrometrace.json").read_text(encoding="utf-8"))["traceEvents"]:
        if event.get("ph") == "C" and event.get("name") in ("DRAM read", "DRAM write"):
            name = event["name"]
            counters[name] = counters.get(name, 0) + 1
    if set(counters) != {"DRAM read", "DRAM write"}:
        raise ValueError("Missing DRAM timeline counters")
    with log.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    return dict(execution_log_sha256=digest, graph=graph, profiled_graph_execute_us=us,
                median_execute_us=statistics.median(us), core=core["htp"], dram_counter_events=counters,
                qhas={k: core[k] for k in ("time_us", "graph_execute_us", "total_dram_read", "total_dram_write",
                                            "peak_vtcm_alloc")}, read_GB_s_over_qhas_time=
                core["total_dram_read"] / (1000 * core["time_us"]))


def decode(execution, compiled, viewer, reader, output):
    viewer, reader = viewer.resolve(strict=True), reader.resolve(strict=True)
    output.mkdir(parents=True, exist_ok=False)
    config = (output / "reader-config.json").resolve()
    config.write_text(json.dumps({"features": {"memory_info": True}}), encoding="utf-8")
    report = {}
    for arm in ("slots-64", "slots-128", "ar1-tapped", "ar1-kv-a8"):
        graph = "layer0_ar1" if arm.startswith("slots-") else "decoder_ar1"
        schematic = (compiled / arm / f"{graph}_schematic.bin").resolve(strict=True)
        log = execution / arm / "qnn-profiling-data.log"
        if not log.exists():
            # ADB pulls of regular files omit the device-side unnumbered symlink.
            parts = list((execution / arm).glob("qnn-profiling-data_*.log"))
            if len(parts) != 1 or parts[0].name != "qnn-profiling-data_0.log":
                raise ValueError(f"Missing or ambiguous execution profile for {arm}")
            log = parts[0]
        log = log.resolve(strict=True)
        folder = output / arm
        folder.mkdir()
        with (folder / "reader.log").open("wb") as stream:
            subprocess.run([viewer, "--reader", reader, "--config", config, "--schematic", schematic,
                            "--input_log", log, "--output", "chrometrace.json"], cwd=folder,
                           stdout=stream, stderr=subprocess.STDOUT, check=True)
        trace = folder / "chrometrace.json"
        if not trace.is_file() or not trace.stat().st_size:
            raise ValueError(f"Reader produced no execution trace for {arm}")
        events = (folder/"events.csv").resolve()
        subprocess.run([viewer, "--input_log", log, "--output", events], cwd=folder,
                       stdout=subprocess.DEVNULL, check=True)
        report[arm] = summarize(folder, events, graph, log)
    (output/"summary.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("execution", "compiled", "viewer", "reader", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    decode(args.execution, args.compiled, args.viewer, args.reader, args.output)
