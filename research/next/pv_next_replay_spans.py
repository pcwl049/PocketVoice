"""Rebuild each paced WAV request from its recorded source spans."""

import argparse
from array import array
from hashlib import file_digest, sha256
import json
from pathlib import Path
import sys
import wave

from pv_next_delivery_audit import reconcile as verify_delivery
from pv_next_eval import require
from pv_next_pc_queues import REQUEST_TERMINALS, reconcile as verify_queues


def pcm_digest(wav, spans):
    digest = sha256()
    for span in spans:
        count = span["samples"]
        if span["kind"] == "silence":
            digest.update(bytes(count * 4))
            continue
        wav.setpos(span["wav_first"])
        pcm = wav.readframes(count)
        require(len(pcm) == count * 2, "Replay WAV ended inside a recorded source span")
        samples = array("h", pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        floats = array("f", (sample / 32768 for sample in samples))
        require(samples.itemsize == 2 and floats.itemsize == 4, "Expected native PCM16 and IEEE float32")
        if sys.byteorder != "little":
            floats.byteswap()
        digest.update(floats)
    return digest.hexdigest()


def verify(records, wav_path, received=None):
    delivery = verify_delivery(records, received_audio=received)
    require(records[0].get("replay_spans") == 1 and delivery.get("complete_audio_span_coverage"),
            "Complete replay WAV source plans are required")
    lifecycle = verify_queues(records)["request_lifecycle"]
    require(lifecycle["complete"], "Replay has unaccounted or ambiguous request outcomes")
    outcomes = {row["segment"]: row["event"] for row in records if row["type"] == "audio_flow"
                and row["event"] in REQUEST_TERMINALS and row["event"] != "disconnected_inflight"}
    for row in records:
        if row["type"] == "audio_flow" and row["event"] == "disconnected_inflight":
            outcomes.setdefault(row["segment"], row["event"])
    require(all(outcomes.get(row["segment"]) != "no_text" for row in records
                if row["type"] in {"stable_text", "fragment", "datagram"}),
            "NoText replay request also contains a text publication")
    source = next(row for row in records if row["type"] == "replay_source")
    plans = [row for row in records if row["type"] == "replay_audio_plan"]
    requests = []
    with wav_path.open("rb") as stream:
        require(file_digest(stream, "sha256").hexdigest() == source["wav_sha256"], "Replay WAV digest changed")
        stream.seek(0)
        with wave.open(stream, "rb") as wav:
            require(wav.getparams()[:4] == (1, 2, 16000, source["samples"]), "Expected the bound PCM16 replay WAV")
            for plan in plans:
                require(pcm_digest(wav, plan["spans"]) == plan["pcm_sha256"],
                        f"Rebuilt PCM differs for segment {plan['segment']}")
                requests.append(dict(segment=plan["segment"], samples=plan["samples"],
                                     outcome=outcomes[plan["segment"]], pcm_sha256=plan["pcm_sha256"],
                                     spans=plan["spans"]))
    return dict(scope="WAV request PCM reproduction from source coordinates",
                wav_sha256=source["wav_sha256"], wav_samples=source["samples"],
                audio_receiver_matches=delivery["audio_receiver_matches"],
                outcomes=lifecycle["outcomes"], verified_requests=requests)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--wav", type=Path, required=True)
    parser.add_argument("--audio-receiver", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    records = [json.loads(line) for line in args.audit.read_bytes().splitlines()]
    received = ([json.loads(line) for line in args.audio_receiver.read_bytes().splitlines()]
                if args.audio_receiver else None)
    result = verify(records, args.wav, received)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
