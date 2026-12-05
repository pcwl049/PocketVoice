"""Reconcile opt-in PC queue and physical UDP observations; localhost is diagnostic."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from pv_next_eval import clean, load_jsonl, require, valid_hash


def check_digest(value, enabled, required):
    if enabled and required:
        require(valid_hash(value), "Missing opted-in packet digest")
    else:
        require(value == "", "Content digest appeared outside its opted-in diagnostic scope")


def capture_coverage(packets):
    grouped = defaultdict(list)
    for packet in packets:
        if packet.get("admitted") == 1 and packet["samples"]:
            generation, first, size = (packet[key] for key in ("generation", "app_first", "samples"))
            require(all(type(value) is int and value >= 0 for value in (generation, first, size)),
                    "Invalid admitted capture coordinates")
            grouped[generation].append((first, first + size))
    result = {}
    for generation, pieces in grouped.items():
        merged = []
        for first, last in sorted(pieces):
            require(not merged or first >= merged[-1][1], "Overlapping capture coverage in one generation")
            if merged and first == merged[-1][1]:
                merged[-1] = merged[-1][0], last
            else:
                merged.append((first, last))
        result[generation] = merged
    return result


def reconcile_audio_plans(plans, packets, windows, audio, digesting, received_audio, replay_samples=None):
    require(len({segment for _, segment in audio}) == len(audio), "Audio segment ID reused across connections")
    source_kind = "capture" if replay_samples is None else "wav"
    coordinate = source_kind + "_first"
    other_coordinate = "wav_first" if replay_samples is None else "capture_first"
    coverage = capture_coverage(packets) if replay_samples is None else {}
    sizes = Counter()
    for (_, segment), events in audio.items():
        if segment not in plans:
            continue
        for event in events:
            if event["event"] in {"queued", "sent", "staged", "legacy_sent"}:
                require(event["samples"] == plans[segment]["samples"] and
                        event["qpc_ticks"] >= plans[segment]["qpc_ticks"], "Audio write differs from its source plan")
    for plan in plans.values():
        expected = 0
        previous_source_end = 0
        ranges = coverage.get(plan["generation"], []) if replay_samples is None else [(0, replay_samples)]
        for span in plan["spans"]:
            count = span["samples"]
            kind = span["kind"]
            require(type(count) is int and count > 0 and type(span["chunk_offset"]) is int
                    and span["chunk_offset"] == expected and kind in {source_kind, "silence", "unmapped"},
                    "Source spans do not partition the audio request")
            if kind == source_kind:
                first = span[coordinate]
                require(other_coordinate not in span, "Audio span mixes capture and replay coordinates")
                require(type(first) is int and first >= 0 and any(
                    a <= first and first + count <= b for a, b in ranges),
                    "Audio request cites samples outside admitted capture coverage or the replay WAV")
                require(first >= previous_source_end, "Audio request repeats or reorders source samples")
                previous_source_end = first + count
                window_id = span["window_id"]
                window = windows.get(window_id) if type(window_id) is int else None
                require(window and window["generation"] == plan["generation"] and
                        window["padded_first"] <= first and first + count <= window["padded_end"],
                        "Audio request cites samples outside its VAD window")
            else:
                require(not {"capture_first", "wav_first", "window_id"}.intersection(span),
                        "Inserted or unmapped audio was labelled as captured")
            sizes[kind] += count
            expected += count
        require(expected == plan["samples"], "Source spans do not cover the whole audio request")
    if received_audio is not None:
        require(digesting and isinstance(received_audio, list) and received_audio,
                "Actual audio receiver verification requires opted-in digests and nonempty observations")
        expected = {segment: dict(segment=segment, samples=plan["samples"], pcm_sha256=plan["pcm_sha256"])
                    for segment, plan in plans.items()}
        observed = {}
        for chunk in received_audio:
            require(chunk["segment"] not in observed, "Duplicate actual received audio frame")
            observed[chunk["segment"]] = chunk
        require(observed == expected, "Actual receiver audio differs from the planned PCM")
    complete = bool(plans) and set(plans) == {segment for _, segment in audio} and not sizes["unmapped"]
    report = dict(audio_plans=len(plans), inserted_silence_samples=sizes["silence"],
                  unmapped_samples=sizes["unmapped"], complete_audio_span_coverage=complete,
                  audio_receiver_matches=received_audio is not None)
    report["captured_samples" if replay_samples is None else "wav_span_samples"] = sizes[source_kind]
    return report


def reconcile(records, received=None, received_audio=None):
    require(len(records) >= 2, "Missing delivery audit header or trailer")
    header, trailer = records[0], records[-1]
    require(header.get("type") == "header" and header.get("schema_version") == 3
            and type(header.get("content_hashes")) is int and header["content_hashes"] in {0, 1}
            and type(header.get("qpc_frequency_hz")) is int and header["qpc_frequency_hz"] > 0,
            "Missing delivery audit format or clock")
    require(trailer.get("type") == "end" and trailer.get("capture_ok") == 1,
            "Missing successful timing audit closure")
    require(received is None or (isinstance(received, list) and len(received) > 0),
            "A receiver ledger must contain actual nonempty packet observations")
    digesting = bool(header["content_hashes"])
    provenance = header.get("audio_provenance", 0)
    require(type(provenance) is int and provenance in {0, 1}, "Invalid audio provenance format")
    replay_spans = header.get("replay_spans", 0)
    require(type(replay_spans) is int and replay_spans in {0, 1} and
            (not replay_spans or (header.get("input") == "realtime_wav" and digesting and not provenance)),
            "Replay spans require hashed WAV input without capture provenance")
    source_audit = provenance or replay_spans
    require(source_audit or received_audio is None, "Audio audit does not contain capture plans")
    audio, fragments, stable = defaultdict(list), defaultdict(list), {}
    datagrams, packets, plans, windows = [], [], {}, {}
    replay_progress = []
    replay_resources = []
    replay_source = None
    for row in records[1:-1]:
        kind = row["type"]
        if kind == "packet":
            packets.append(row)
            continue
        if kind == "replay_progress":
            require(header.get("input") == "realtime_wav" and not provenance
                    and type(row.get("samples")) is int and type(row.get("qpc_ticks")) is int
                    and row["qpc_ticks"] > 0, "Invalid replay progress observation")
            require((replay_progress and row["samples"] > replay_progress[-1]["samples"]
                     and row["qpc_ticks"] > replay_progress[-1]["qpc_ticks"])
                    or (not replay_progress and row["samples"] == 0), "Unordered replay progress")
            replay_progress.append(row)
            continue
        if kind == "replay_source":
            require(header.get("input") == "realtime_wav" and replay_source is None and not replay_progress
                    and type(row.get("samples")) is int and row["samples"] > 0,
                    "Invalid replay source observation")
            check_digest(row["wav_sha256"], digesting, True)
            replay_source = row
            continue
        if kind == "replay_resource":
            expected = ("opening", "closing")
            require(header.get("input") == "realtime_wav" and not provenance
                    and len(replay_resources) < len(expected) and row["phase"] == expected[len(replay_resources)]
                    and all(type(row[key]) is int for key in ("qpc_before", "qpc_after", "pc_working_set_bytes",
                                                             "pc_peak_working_set_bytes"))
                    and 0 < row["qpc_before"] <= row["qpc_after"]
                    and 0 < row["pc_working_set_bytes"] <= row["pc_peak_working_set_bytes"],
                    "Invalid replay resource observation")
            replay_resources.append(row)
            continue
        if (kind == "vad_window" and provenance) or kind == "replay_vad_window":
            require(kind != "replay_vad_window" or replay_spans, "Missing replay span declaration")
            identifier, generation, padded_first, speech_first, speech_end, padded_end = (
                row[key] for key in ("window_id", "generation", "padded_first", "speech_first", "speech_end", "padded_end")
            )
            require(all(type(value) is int for value in
                        (identifier, generation, padded_first, speech_first, speech_end, padded_end))
                    and identifier > 0 and identifier not in windows and generation >= 0
                    and 0 <= padded_first <= speech_first < speech_end <= padded_end,
                    "Invalid or repeated VAD window")
            windows[identifier] = row
            continue
        if kind in {"vad_window", "stage"}:
            continue
        require(type(row.get("qpc_ticks")) is int and row["qpc_ticks"] > 0 and
                type(row.get("segment")) is int and row["segment"] >= 0, "Invalid delivery event clock or segment")
        if kind == "audio_flow":
            require(clean(row["event"]) and type(row["connection"]) is int and row["connection"] > 0,
                    "Invalid negotiated audio event identity")
            if row["segment"]:
                audio[row["connection"], row["segment"]].append(row)
        elif kind in {"audio_plan", "replay_audio_plan"}:
            require((provenance if kind == "audio_plan" else replay_spans)
                    and row["segment"] > 0 and row["segment"] not in plans
                    and type(row["generation"]) is int and row["generation"] >= 0
                    and type(row["samples"]) is int and row["samples"] > 0
                    and isinstance(row["spans"], list), "Invalid or repeated audio capture plan")
            check_digest(row["pcm_sha256"], digesting, True)
            plans[row["segment"]] = row
        elif kind == "stable_text":
            require(row["segment"] > 0 and row["segment"] not in stable and type(row["bytes"]) is int and row["bytes"] > 0,
                    "Repeated or invalid stable text commit")
            check_digest(row["text_sha256"], digesting, True)
            stable[row["segment"]] = row
        elif kind in {"fragment", "datagram"}:
            require(type(row["id"]) is int and row["id"] >= 0 and
                    type(row["paired_id"]) is int and row["paired_id"] >= 0, "Invalid fragment identity")
            if kind == "fragment":
                require(row["id"] > 0 or row["event"] == "formatter_duplicate", "Unkeyed logical fragment")
                check_digest(row["packet_sha256"], digesting, row["event"] in {"planned", "eligible"})
                if row["id"]:
                    fragments[row["id"]].append(row)
            else:
                require(row["id"] > 0 and type(row["sent"]) is int and row["sent"] in {0, 1}
                        and type(row["bytes"]) is int and row["bytes"] > 0
                        and row["send_id"] == len(datagrams) + 1, "Invalid physical send identity or outcome")
                check_digest(row["packet_sha256"], digesting, True)
                datagrams.append(row)
        else:
            raise ValueError("Unexpected delivery audit record")

    if header.get("input") == "realtime_wav":
        require(len(replay_progress) >= 2 and not packets and not provenance,
                "Replay audit lacks measured progress or contains WASAPI provenance")
        if replay_source is not None:
            require(replay_source["samples"] == replay_progress[-1]["samples"], "Replay source was not fully consumed")
        if replay_spans:
            require(replay_source is not None and all(row["padded_end"] <= replay_source["samples"]
                    for row in windows.values()), "Replay VAD window exceeds the WAV or the source is missing")
        if replay_resources:
            require(len(replay_resources) == 2
                    and records[-2] is replay_resources[1]
                    and replay_resources[0]["qpc_after"] <= replay_progress[0]["qpc_ticks"]
                    and replay_progress[-1]["qpc_ticks"] <= replay_resources[1]["qpc_before"]
                    and all(row["qpc_ticks"] <= replay_resources[1]["qpc_before"] for row in datagrams)
                    and replay_resources[0]["pc_peak_working_set_bytes"] <= replay_resources[1]["pc_peak_working_set_bytes"],
                    "Replay resource readings do not bracket the playback")

    admitted = {}
    resolved = set()
    covered = set()
    ticks = header["qpc_frequency_hz"]
    for identifier, events in fragments.items():
        types = Counter(row["event"] for row in events)
        require(types["planned"] == 1 and types["admitted"] <= 1
                and len({event["segment"] for event in events}) == 1, "Invalid logical fragment plan")
        if types["admitted"]:
            admitted[identifier] = next(row for row in events if row["event"] == "admitted")
            if types["expired"] or types["cleared"] or types["session_ended"]:
                resolved.add(identifier)
    successful, text_ages = [], []
    used_attempts = set()
    unconfirmed_completions = 0
    for row in datagrams:
        identifier = row["id"]
        related = [identifier] + ([row["paired_id"]] if row["paired_id"] else [])
        require(len(set(related)) == len(related) and all(key in admitted for key in related),
                "Physical send was not admitted as a logical fragment")
        require(all(admitted[key]["segment"] == row["segment"] and
                    admitted[key]["qpc_ticks"] <= row["qpc_ticks"] for key in related),
                "Physical send precedes admission or crosses a publication")
        eligible = [(number, event) for number, event in enumerate(fragments[identifier])
                    if event["event"] == "eligible" and event["qpc_ticks"] <= row["qpc_ticks"]]
        require(eligible, "Physical packet has no eligible attempt")
        number, attempt = eligible[-1]
        require((identifier, number) not in used_attempts, "An eligible attempt was reused for more than one datagram")
        used_attempts.add((identifier, number))
        require(attempt["paired_id"] == row["paired_id"] and attempt["packet_sha256"] == row["packet_sha256"],
                "Physical packet differs from the actual eligible attempt")
        if row["sent"]:
            require(not covered.intersection(related), "Logical fragment sent more than once")
            successful.append(dict(sha256=row["packet_sha256"], bytes=row["bytes"]))
            covered.update(related)
            unconfirmed_completions += not any(
                event["event"] == "completed" and event["qpc_ticks"] >= row["qpc_ticks"]
                and event["paired_id"] == row["paired_id"] for event in fragments[identifier]
            )
            text_ages.extend((row["qpc_ticks"] - admitted[key]["qpc_ticks"]) * 1000 / ticks for key in related)
    require(not covered & resolved, "A delivered fragment also has a discard terminal")
    if received is not None:
        require(digesting and received == successful, "Local UDP receipt differs from successful physical sends")

    audio_ages = []
    audio_states = Counter()
    closed_audio = 0
    for (_, segment), events in audio.items():
        names = Counter(event["event"] for event in events)
        audio_states.update(names)
        if names["queued"] and names["sent"]:
            require(names["queued"] == names["sent"] == 1, "Repeated nominal audio queue or send event")
            queued = next(row for row in events if row["event"] == "queued")
            sent = next(row for row in events if row["event"] == "sent")
            require(queued["qpc_ticks"] <= sent["qpc_ticks"], "Audio completed sending before enqueue")
            audio_ages.append((sent["qpc_ticks"] - queued["qpc_ticks"]) * 1000 / ticks)
        required = ("queued", "send_begin", "sent", "reply_available", "text")
        allowed = {*required, "accepted", "staged"}
        if segment in stable and set(names) <= allowed and all(names[event] == 1 for event in required):
            marks = {row["event"]: row["qpc_ticks"] for row in events}
            sequence = [marks[event] for event in required[:-1]] + [stable[segment]["qpc_ticks"], marks["text"]]
            closed_audio += sequence == sorted(sequence)
    unresolved = len(admitted.keys() - resolved - covered)
    replay_samples = replay_source["samples"] if replay_spans else None
    mapping = reconcile_audio_plans(plans, packets, windows, audio, digesting, received_audio,
                                    replay_samples) if source_audit else {}
    complete = (bool(audio and successful) and closed_audio == len(audio)
                and not unresolved and not resolved and not unconfirmed_completions
                and (not source_audit or mapping["complete_audio_span_coverage"]))
    return dict(scope="PC delivery observations; independent localhost receipt does not prove VRChat display",
                content_hashes=digesting, pc_audio_events=dict(audio_states), audio_requests=len(audio),
                stable_commits=len(stable), admitted_fragments=len(admitted),
                discarded_fragments=len(resolved), delivered_fragments=len(covered),
                unresolved_fragments=unresolved, unconfirmed_completions=unconfirmed_completions,
                datagram_attempts=len(datagrams), successful_datagrams=len(successful),
                complete_pc_delivery=complete,
                local_receiver_matches=received is not None, max_audio_admission_to_write_ms=max(audio_ages, default=None),
                max_fragment_admission_to_send_ms=max(text_ages, default=None), **mapping)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", required=True, type=Path)
    parser.add_argument("--receiver", type=Path)
    parser.add_argument("--audio-receiver", type=Path)
    parser.add_argument("--require-complete", action="store_true", help="Reject an empty or incomplete PC delivery ledger")
    args = parser.parse_args()
    try:
        receiver = json.loads(args.receiver.read_text(encoding="utf-8")) if args.receiver else None
        require(not args.receiver or isinstance(receiver, list), "Expected a receiver packet array")
        received_audio = json.loads(args.audio_receiver.read_text(encoding="utf-8")) if args.audio_receiver else None
        require(not args.audio_receiver or isinstance(received_audio, list), "Expected an audio receiver packet array")
        report = reconcile(list(load_jsonl(args.audit)), receiver, received_audio)
        require(not args.require_complete or report["complete_pc_delivery"], "PC delivery ledger was incomplete")
        print(json.dumps(report, indent=2))
    except (ValueError, KeyError, OSError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
