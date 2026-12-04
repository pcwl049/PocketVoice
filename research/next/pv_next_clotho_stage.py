"""Stage provisional listening candidates from the verified Clotho release archive."""

import argparse
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
import random
from secrets import token_hex
import subprocess
from tempfile import TemporaryDirectory
import wave
from zlib import crc32

from pv_next_clotho_archive_directory import ARCHIVE_BYTES, PUBLISHED_MD5, SOURCE
from pv_next_demand_review_pair import packet_consensus, read
from pv_next_eval import require


PILOT_COUNT = 168
SEED = 20261203


def select(candidates):
    groups = {}
    for row in sorted(candidates, key=lambda item: int(item["freesound_id"])):
        group = row["credited_manufacturer_group"]
        path = row["release_member"]
        # Windows bsdtar's name-list matching does not reliably round-trip non-ASCII paths.
        safe_name = path.lower().endswith(".wav") and all(
            " " <= char <= "~" and char not in '<>:"/\\|?*[]' for char in path
        )
        if group and row["source_sample_offsets"] and row["per_clip_license"] == "CC0-1.0" and safe_name:
            groups.setdefault(group, []).append(row)
    require(len(groups) >= PILOT_COUNT, "Insufficient distinct provisional groups")
    rng = random.Random(SEED)
    return [rng.choice(groups[group]) for group in rng.sample(sorted(groups), PILOT_COUNT)]


def stage_wav(path, row, listening):
    raw = path.read_bytes()
    require(len(raw) == row["uncompressed_bytes"] and f"{crc32(raw):08x}" == row["crc32"],
            "Extracted Clotho member differs from the release directory")
    with wave.open(BytesIO(raw), "rb") as stream:
        frames = stream.getnframes()
        require(stream.getparams()[:3] == (1, 2, 44100) and frames > 0,
                "Unexpected Clotho source PCM geometry")
        pcm = stream.readframes(frames)
    require(len(pcm) == frames * 2, "Truncated Clotho PCM data")
    source_id = row["freesound_id"]
    review_id = token_hex(10)
    name = review_id + ".wav"
    canonical = BytesIO()
    with wave.open(canonical, "wb") as output:
        output.setparams((1, 2, 44100, frames, "NONE", "not compressed"))
        output.writeframes(pcm)
    review_wav = canonical.getvalue()
    with (listening / name).open("xb") as output:
        output.write(review_wav)
    return dict(row, id=review_id, wav=name, source_root=f"Clotho:4783391:{source_id}",
                sample_rate=44100, source_channel=1, source_window=[0, frames],
                archive_wav_sha256=sha256(raw).hexdigest(), wav_sha256=sha256(review_wav).hexdigest(),
                pcm_sha256=sha256(pcm).hexdigest())


def stage(directory, archive, out, tar):
    raw = directory.read_bytes()
    index = json.loads(raw)
    require(index["dataset"] == SOURCE and index["matched_candidates"] == len(index["candidates"]) == 399
            and index["approved_exposure_seconds"] == 0, "Unexpected provisional Clotho directory receipt")
    require(archive.stat().st_size == ARCHIVE_BYTES, "Wrong Clotho release archive size")
    with archive.open("rb") as stream:
        require(file_digest(stream, "md5").hexdigest() == PUBLISHED_MD5, "Wrong Clotho release archive MD5")
    selected = select(index["candidates"])
    members = ["evaluation/" + row["release_member"] for row in selected]
    require(len({name.casefold() for name in members}) == PILOT_COUNT, "Clotho output names collide")
    out.mkdir()
    listening = out / "listening"
    listening.mkdir()
    with TemporaryDirectory(dir=out, prefix="private-extraction-") as working:
        working = Path(working)
        names = working / "members.txt"
        names.write_text("\n".join(members) + "\n", encoding="ascii")
        subprocess.run([tar, "-xf", str(archive.resolve()), "-C", str(working), "-T", str(names)],
                       check=True, timeout=300)
        extracted = {str(path.relative_to(working).as_posix()) for path in (working / "evaluation").rglob("*")
                     if path.is_file()}
        require(extracted == set(members), "Extracted Clotho member set differs from selection")
        rows = [stage_wav(working / name, row, listening) for name, row in zip(members, selected)]
    require(len({row["pcm_sha256"] for row in rows}) == PILOT_COUNT, "Repeated Clotho PCM in the pilot")
    report = dict(scope="provisional independent listening, no approved exposure", release=SOURCE,
                  full_archive_md5=PUBLISHED_MD5, directory_receipt_sha256=sha256(raw).hexdigest(), seed=SEED,
                  human_review_complete=False, approved_exposure_seconds=0,
                  listening_seconds=sum(row["source_window"][1] for row in rows) / 44100, recordings=rows)
    receipt = (json.dumps(report, indent=2) + "\n").encode()
    (out / "source-receipts.json").write_bytes(receipt)
    entries = []
    for row in rows:
        entry = {key: row[key] for key in ("id", "wav", "pcm_sha256", "sample_rate", "source_window")}
        entries.append(dict(entry, decision=None, retained_windows=[]))
    template = dict(observer_id=None, source_receipt_sha256=sha256(receipt).hexdigest(), entries=entries)
    (listening / "review-template.json").write_text(json.dumps(template, indent=2) + "\n", encoding="utf-8")


def reconcile(packet, first, second):
    receipt, digest = read(packet / "source-receipts.json")
    require(receipt["release"] == SOURCE and receipt["full_archive_md5"] == PUBLISHED_MD5
            and receipt["approved_exposure_seconds"] == 0 and receipt["human_review_complete"] is False,
            "Expected the provisional Clotho listening packet")
    items = receipt["recordings"]
    groups = {row["credited_manufacturer_group"] for row in items}
    require(len(groups) == PILOT_COUNT and None not in groups and all(
        row["per_clip_license"] == "CC0-1.0" and row["source_sample_offsets"]
        and row["source_root"] == "Clotho:4783391:" + row["freesound_id"] for row in items
    ), "Clotho packet does not match the planned selection")
    return packet_consensus(packet, first, second, items, digest, PILOT_COUNT, 44100, bind_packet=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("stage")
    prepare.add_argument("--directory", type=Path, required=True)
    prepare.add_argument("--archive", type=Path, required=True)
    prepare.add_argument("--out", type=Path, required=True)
    prepare.add_argument("--tar", default="tar")
    review = commands.add_parser("review-pair")
    for name in ("packet", "review-a", "review-b", "out"):
        review.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.command == "stage":
        stage(args.directory, args.archive, args.out, args.tar)
    else:
        report = reconcile(args.packet, args.review_a, args.review_b)
        with args.out.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2)
            output.write("\n")


if __name__ == "__main__":
    main()
