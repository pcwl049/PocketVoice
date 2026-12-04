"""Reconcile independent interval reviews of the provisional FSD50K pilot."""

import argparse
from collections import Counter
import json
from pathlib import Path

from pv_next_demand_review_pair import packet_consensus, read
from pv_next_eval import require, valid_hash
from pv_next_negative_eval_metadata import FAMILIES


def reconcile(packet, first, second):
    receipt, digest = read(packet / "source-receipts.json")
    require(receipt["scope"] == "provisional listening pilot, no approved exposure"
            and receipt["approved_exposure_seconds"] == 0 and receipt["human_review_complete"] is False,
            "Expected the provisional FSD50K pilot evidence status")
    clips = receipt["clips"]
    categories = Counter(clip["category"] for clip in clips)
    groups = {clip["uploader_group_sha256"] for clip in clips}
    require(categories == dict.fromkeys(FAMILIES, 4) and len(groups) == 16 and all(map(valid_hash, groups)),
            "Expected four independently staged clips per family")
    items = []
    for clip in clips:
        uid, source_id = clip["review_id"], clip["official_clip_id"]
        require(isinstance(source_id, str) and source_id.isascii() and source_id.isdecimal()
                and clip["member"] == f"FSD50K.eval_audio/{source_id}.wav"
                and type(clip["frames"]) is int and clip["frames"] > 0, "Invalid FSD50K source metadata")
        items.append(dict(id=uid, source_root=f"FSD50K:4060432:{source_id}", wav=uid + ".wav",
                          sample_rate=clip["sample_rate"], source_channel=1, source_window=[0, clip["frames"]],
                          wav_sha256=clip["wav_sha256"], pcm_sha256=clip["pcm_sha256"]))
    consensus = packet_consensus(packet, first, second, items, digest, 16, 44100, bind_packet=True)
    consensus["arbitration_required_count"] = sum(row["needs_arbitration"] for row in consensus["recordings"])
    return consensus


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("packet", "review-a", "review-b", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    report = reconcile(args.packet, args.review_a, args.review_b)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
