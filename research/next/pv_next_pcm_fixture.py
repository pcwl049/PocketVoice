"""Compare public-fixture source PCM, PC plans, and actual TCP observations."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from pv_next_delivery_audit import reconcile
from pv_next_eval import load_jsonl, require


def reconstruct(records, captured, received):
    report = reconcile(records, received_audio=received)
    require(report.get("complete_audio_span_coverage") and report["audio_receiver_matches"],
            "Fixture needs complete span coverage and actual TCP observations")
    # The fixture records admitted float32 bytes in callback order, before the
    # pre-roll buffer or VAD can alter their placement.
    sources = defaultdict(bytearray)
    offset = 0
    for packet in records:
        if packet["type"] != "packet" or packet["admitted"] != 1 or not packet["samples"]:
            continue
        size = packet["samples"] * 4
        source = sources[packet["generation"]]
        require(len(source) == packet["app_first"] * 4 and offset + size <= len(captured),
                "Fixture capture dump does not match the admitted audio timeline")
        source.extend(captured[offset:offset + size])
        offset += size
    require(offset == len(captured) and offset > 0, "Fixture capture dump size differs from the timeline")

    rebuilt = []
    for plan in records:
        if plan["type"] != "audio_plan":
            continue
        digest = sha256()
        for span in plan["spans"]:
            size = span["samples"] * 4
            if span["kind"] == "capture":
                start = span["capture_first"] * 4
                digest.update(sources[plan["generation"]][start:start + size])
            else:
                digest.update(bytes(size))
        rebuilt.append(dict(segment=plan["segment"], samples=plan["samples"], pcm_sha256=digest.hexdigest()))
    require(rebuilt == received, "Reconstructed source PCM differs from the actual TCP frames")
    return dict(source_samples=offset // 4, verified_segments=rebuilt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--fixture-source", type=Path, required=True)
    parser.add_argument("--audio-receiver", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = reconstruct(list(load_jsonl(args.audit)), args.fixture_source.read_bytes(),
                             json.loads(args.audio_receiver.read_text(encoding="utf-8")))
        print(json.dumps(result, indent=2))
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
