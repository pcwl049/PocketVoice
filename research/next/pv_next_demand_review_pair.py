"""Reconcile two completed interval reviews of the same private DEMAND packet."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import wave

from pv_next_critical import intersect, spans
from pv_next_eval import duplicate_keys, invalid_constant, require


def read(path):
    raw = path.read_bytes()
    value = json.loads(raw, object_pairs_hook=duplicate_keys, parse_constant=invalid_constant)
    return value, sha256(raw).hexdigest()


def reviews(path, sources, packet_sha256=None):
    record, digest = read(path)
    if packet_sha256 is not None:
        require(record.get("source_receipt_sha256") == packet_sha256,
                "Review belongs to a different source packet")
    observer = record["observer_id"]
    require(isinstance(observer, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", observer),
            "Each reviewer needs an opaque, nonempty ID")
    entries = {}
    for row in record["entries"]:
        uid = row["id"]
        require(uid in sources and uid not in entries, "Unknown or duplicated review item")
        source = sources[uid]
        require(all(row[key] == source[key] for key in ("pcm_sha256", "wav", "sample_rate", "source_window")),
                "Reviewer item differs from the originally issued file")
        require(row["decision"] in {"retain", "exclude", "uncertain"}, "Review item is unfinished")
        selected = spans(row["retained_windows"], source["source_window"][1])
        require(bool(selected) == (row["decision"] == "retain"), "Only a retain decision can contain accepted intervals")
        entries[uid] = row["decision"], selected
    require(entries.keys() == sources.keys(), "An independent review omitted an item")
    return observer, entries, digest


def validate_source(out, source, rate=16000):
    require(re.fullmatch(r"[a-f0-9]{20}", source["id"]) and source["wav"] == source["id"] + ".wav"
            and source["sample_rate"] == rate and source["source_channel"] == 1,
            "Unexpected source identity or archive channel")
    wav = (out / "listening" / source["wav"]).read_bytes()
    require(sha256(wav).hexdigest() == source["wav_sha256"], "Listening WAV changed")
    with wave.open(BytesIO(wav), "rb") as reader:
        frames = reader.getnframes()
        require(reader.getparams()[:3] == (1, 2, rate) and source["source_window"] == [0, frames],
                "Listening WAV geometry changed")
        pcm = reader.readframes(frames)
    require(len(pcm) == frames * 2 and sha256(pcm).hexdigest() == source["pcm_sha256"], "Listening PCM changed")


def packet_consensus(out, first_path, second_path, items, receipt_hash, count, rate, bind_packet=False):
    sources = {row["id"]: row for row in items}
    require(len(sources) == len(items) == count and len({row["source_root"] for row in items}) == count
            and len({row["pcm_sha256"] for row in items}) == count, f"Expected {count} different source recordings")
    packet_sha256 = receipt_hash if bind_packet else None
    left_id, left, left_hash = reviews(first_path, sources, packet_sha256)
    right_id, right, right_hash = reviews(second_path, sources, packet_sha256)
    require(left_id != right_id and left_hash != right_hash, "Two distinct reviewers are required")
    agreed_samples, results = 0, []
    for uid, item in sorted(sources.items()):
        validate_source(out, item, rate)
        a, first = left[uid]
        b, second = right[uid]
        agreed = intersect(first, second)
        agreed_samples += sum(end - start for start, end in agreed)
        results.append(dict(id=uid, source_root=item["source_root"], pcm_sha256=item["pcm_sha256"],
                            agreed_intervals=agreed, needs_arbitration=(a, first) != (b, second)
                            or "uncertain" in (a, b)))
    return dict(scope="joint interval listening consensus; pending formal sealing and measured playback",
                source_receipt_sha256=receipt_hash, reviewer_return_sha256=[left_hash, right_hash],
                candidate_consensus_seconds=agreed_samples / rate, observed_g04_exposure_seconds=0,
                recordings=results)


def reconcile(out, first_path, second_path):
    receipt, receipt_hash = read(out / "source-receipts.json")
    return packet_consensus(out, first_path, second_path, receipt["recordings"], receipt_hash, 15, 16000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("packet", "review-a", "review-b", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    result = reconcile(args.packet, args.review_a, args.review_b)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
