"""Summarize recorded QNN BASIC events and process resources per AR1 request."""
import argparse
from collections import Counter
import json
from pathlib import Path


GRAPH_LABELS = ("cnn", "encoder", "decoder_ar64", "decoder_ar1", "head")
USAGE_LABELS = ("user_us", "system_us", "process_peak_rss_kib", "minor_faults", "major_faults")
EVENT_LABELS = {"3001": "host_rpc_us", "3002": "htp_rpc_us", "3004": "accelerator_us"}


def requests(log):
    row = None
    for line in log.read_text(encoding="utf-8-sig").splitlines():
        kind, *values = line.split(",")
        if kind == "wav":
            if row is not None:
                raise ValueError(f"Missing request_usage for {row['wav']} in {log}")
            row = dict(wav=values[0], log=str(log), tokens=[], qnn_by_graph={})
        if row is None:
            continue
        if kind == "qnn_timing":
            graph, event, value = values
            row["qnn_by_graph"].setdefault(graph, Counter())[EVENT_LABELS[event]] += int(value)
        elif kind == "graph_calls":
            row[kind] = dict(zip(GRAPH_LABELS, map(int, values), strict=True))
        elif kind == "token":
            if int(values[0]) != len(row["tokens"]):
                raise ValueError(f"Non-contiguous token tape for {row['wav']} in {log}")
            row["tokens"].append(int(values[1]))
        elif kind == "stop":
            row[kind] = values[0]
        elif kind in ("first_token_wall_ms", "warm_wall_ms", "kv_update_ms"):
            row[kind] = float(values[0])
        elif kind == "request_usage":
            row[kind] = dict(zip(USAGE_LABELS, map(int, values), strict=True))
            if "stop" not in row or "graph_calls" not in row:
                raise ValueError(f"Incomplete request for {row['wav']} in {log}")
            yield row
            row = None
    if row is not None:
        raise ValueError(f"Unterminated request for {row['wav']} in {log}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("logs", type=Path, nargs="+")
    args = parser.parse_args()
    rows = [row for log in args.logs for row in requests(log)]
    if not rows:
        raise ValueError("No complete requests")
    args.output.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf8")
    print(f"Exported {len(rows)} complete requests")


if __name__ == "__main__":
    main()
