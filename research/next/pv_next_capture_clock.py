"""Inspect opt-in WASAPI hardware anchors without opening a recording."""
import argparse
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path

from pv_next_eval import load_jsonl, require


PACKET_NUMBERS = (
    "stream", "generation", "converter_epoch", "app_first", "samples", "source_first",
    "normalized_first", "device_frame", "qpc_100ns", "source_rate", "source_frames",
    "generation_at_read", "qpc_read_before", "qpc_read_after",
)


def read_audit(path):
    records = list(load_jsonl(path))
    require(len(records) >= 2, "Missing timing audit header or trailer")
    header, trailer = records[0], records[-1]
    require(header.get("type") == "header" and type(header.get("schema_version")) is int
            and header["schema_version"] in {1, 2, 3}
            and header.get("input") in {"wasapi_input", "wasapi_loopback"}
            and header.get("target_rate") == 16000 and type(header.get("qpc_frequency_hz")) is int
            and header["qpc_frequency_hz"] > 0, "Unsupported timing audit header")
    require(trailer.get("type") == "end" and type(trailer.get("capture_ok")) is int
            and trailer["capture_ok"] in {0, 1}, "Missing cleanly closed timing audit")
    packets, stages, windows = [], [], []
    for row in records[1:-1]:
        kind = row["type"]
        if kind == "packet":
            if header["schema_version"] == 1:
                row.setdefault("admitted", 1)
            require(all(type(row.get(key)) is int and row[key] >= 0 for key in PACKET_NUMBERS)
                    and min(row["stream"], row["source_rate"], row["source_frames"]) > 0,
                    "Invalid packet coordinates")
            require(all(type(row.get(key)) is int and row[key] in {0, 1}
                        for key in ("admitted", "timestamp_valid", "discontinuity", "silent")), "Invalid WASAPI flags")
            packets.append(row)
        elif kind == "stage":
            require(isinstance(row["event"], str) and type(row["segment"]) is int and row["segment"] > 0
                    and type(row["qpc_ticks"]) is int and row["qpc_ticks"] > 0, "Invalid QPC stage")
            stages.append(row)
        elif kind == "vad_window":
            keys = ("generation", "speech_first", "speech_end", "padded_first", "padded_end")
            require(all(type(row.get(key)) is int and row[key] >= 0 for key in keys)
                    and row["padded_first"] <= row["speech_first"] < row["speech_end"] <= row["padded_end"],
                    "Invalid VAD sample window")
            windows.append(row)
        elif header["schema_version"] == 3 and kind in {"audio_flow", "audio_plan", "stable_text", "fragment", "datagram"}:
            require(type(row.get("qpc_ticks")) is int and row["qpc_ticks"] > 0,
                    "Missing delivery audit clock")
        else:
            raise ValueError("Unexpected timing audit record")
    return header, trailer, packets, stages, windows


def clock_fault(row, frequency):
    if not row["admitted"]:
        return "not_admitted"
    if not row["timestamp_valid"]:
        return "wasapi_timestamp_error"
    if row["generation_at_read"] != row["generation"]:
        return "generation_changed_between_read_and_admission"
    if not row["qpc_100ns"] or not 0 < row["qpc_read_before"] <= row["qpc_read_after"]:
        return "invalid_read_clock"
    # The device timestamp is in 100 ns, while the bracket uses QPC ticks.
    if row["qpc_100ns"] * frequency > row["qpc_read_after"] * 10_000_000:
        return "hardware_timestamp_after_read"
    return None


def same_epoch(a, b):
    return all(a[key] == b[key] for key in ("stream", "generation", "converter_epoch", "source_rate"))


def valid_neighbours(a, b, frequency, max_drift_ppm=None):
    adjacent = (same_epoch(a, b) and not b["discontinuity"]
            and clock_fault(a, frequency) is None and clock_fault(b, frequency) is None
            and a["source_first"] + a["source_frames"] == b["source_first"]
            and a["device_frame"] + a["source_frames"] == b["device_frame"]
            and a["normalized_first"] + a["samples"] == b["normalized_first"]
            and a["app_first"] + a["samples"] == b["app_first"]
            and a["qpc_100ns"] < b["qpc_100ns"])
    if not adjacent or max_drift_ppm is None:
        return adjacent
    expected = Fraction(a["source_frames"] * 10_000_000, a["source_rate"])
    measured = b["qpc_100ns"] - a["qpc_100ns"]
    return abs(measured - expected) <= expected * max_drift_ppm / 1_000_000 + 1


def map_sample(header, packets, generation, sample, max_drift_ppm=None):
    containing = [index for index, packet in enumerate(packets) if packet["generation"] == generation
                  and packet["admitted"]
                  and packet["app_first"] <= sample < packet["app_first"] + packet["samples"]]
    require(len(containing) == 1, "Sample is outside capture coverage or has ambiguous ownership")
    owner_index, = containing
    owner = packets[owner_index]
    frequency = header["qpc_frequency_hz"]
    require(clock_fault(owner, frequency) is None, "The sample was admitted during an invalid capture packet")
    ordinal = owner["normalized_first"] + sample - owner["app_first"]
    position = Fraction(ordinal * owner["source_rate"], header["target_rate"])
    left = right = owner_index
    while left and valid_neighbours(packets[left - 1], packets[left], frequency, max_drift_ppm):
        left -= 1
    while right + 1 < len(packets) and valid_neighbours(packets[right], packets[right + 1], frequency, max_drift_ppm):
        right += 1
    for a, b in zip(packets[left:right], packets[left + 1:right + 1]):
        if a["source_first"] <= position <= b["source_first"]:
            fraction = (position - a["source_first"]) / (b["source_first"] - a["source_first"])
            qpc = a["qpc_100ns"] + fraction * (b["qpc_100ns"] - a["qpc_100ns"])
            return dict(generation=generation, sample=sample, stream=owner["stream"],
                        converter_epoch=owner["converter_epoch"],
                        source_frame=[position.numerator, position.denominator],
                        interpolated_qpc_100ns=[qpc.numerator, qpc.denominator],
                        anchors=[{k: row[k] for k in ("device_frame", "source_first", "qpc_100ns",
                                                      "qpc_read_before", "qpc_read_after")} for row in (a, b)],
                        scope="Interpolation only; calibrated capture/annotation uncertainty is still required")
    raise ValueError("Sample has no adjacent valid hardware anchors in its capture epoch")


def summarize(header, trailer, packets, stages, windows):
    frequency = header["qpc_frequency_hz"]
    faults = Counter(fault for row in packets if row["admitted"] and
                     (fault := clock_fault(row, frequency)) is not None)
    valid_edges = sum(valid_neighbours(a, b, frequency) for a, b in zip(packets, packets[1:]))
    breaks = sum(same_epoch(a, b) and not valid_neighbours(a, b, frequency) for a, b in zip(packets, packets[1:]))
    return dict(scope="diagnostic WASAPI and PC clock observations, not a G05 decision",
                input=header["input"], capture_ok=bool(trailer["capture_ok"]),
                raw_packets=len(packets), rejected_packets=sum(not row["admitted"] for row in packets),
                normalized_samples=sum(row["samples"] for row in packets if row["admitted"]),
                timestamp_faults=dict(faults), valid_anchor_edges=valid_edges, within_epoch_breaks=breaks,
                stage_counts=dict(Counter(row["event"] for row in stages)), vad_windows=len(windows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--generation", type=int)
    parser.add_argument("--sample", type=int)
    parser.add_argument("--max-drift-ppm", type=int, help="Optional externally set adjacent hardware-clock tolerance")
    args = parser.parse_args()
    try:
        require((args.generation is None) == (args.sample is None), "Use --generation and --sample together")
        require(args.max_drift_ppm is None or
                (args.sample is not None and 0 <= args.max_drift_ppm < 1_000_000), "Invalid mapping drift tolerance")
        header, trailer, packets, stages, windows = read_audit(args.audit)
        report = summarize(header, trailer, packets, stages, windows)
        if args.generation is not None:
            require(trailer["capture_ok"] == 1 and args.generation >= 0 and args.sample >= 0,
                    "Mapping requires a successful capture and nonnegative coordinates")
            report["sample_mapping"] = map_sample(header, packets, args.generation, args.sample, args.max_drift_ppm)
        print(json.dumps(report, indent=2))
    except (KeyError, ValueError, OSError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
