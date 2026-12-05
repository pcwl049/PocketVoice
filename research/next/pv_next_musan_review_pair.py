"""Reconcile two independent interval reviews of the same private MUSAN packet."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from pv_next_demand_review_pair import packet_consensus, read
from pv_next_eval import require
from pv_next_musan_stage import REPOSITORY, REVISION, SCOPE, UPSTREAM, review_items


def reconcile(packet, first, second):
    receipt, digest = read(packet / "source-receipts.json")
    require(receipt["scope"] == SCOPE and receipt["revision"] == REVISION
            and receipt["mirror"] == REPOSITORY and receipt["upstream"] == UPSTREAM
            and receipt["approved_exposure_seconds"] == 0 and receipt["acquired_clips"] > 0,
            "Expected a provisional MUSAN packet with no approved exposure")
    require(sha256((packet / "SoundBible-LICENSE.txt").read_bytes()).hexdigest() == receipt["license_sha256"],
            "SoundBible attribution index differs from the issued packet")
    result = packet_consensus(packet, first, second, review_items(receipt), digest,
                              receipt["acquired_clips"], 16000, bind_packet=True)
    settled, pending, disagreements = 0, 0, 0
    for row in result["recordings"]:
        samples = sum(end - start for start, end in row["agreed_intervals"])
        if row["needs_arbitration"]:
            disagreements += 1
            pending += samples
        else:
            settled += samples
    result.update(candidate_consensus_seconds=settled / 16000, pending_arbitration_overlap_seconds=pending / 16000,
                  arbitration_required_count=disagreements)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("packet", "review-a", "review-b", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    result = reconcile(args.packet, args.review_a, args.review_b)
    with args.out.open("x", encoding="utf-8") as report:
        json.dump(result, report, indent=2)
        report.write("\n")


if __name__ == "__main__":
    main()
