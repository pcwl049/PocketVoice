"""Prepare a local independent listening packet from the traceable MUSAN SoundBible mirror."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from secrets import token_hex
import subprocess
from urllib.error import URLError
from urllib.request import urlopen
import wave

from pv_next_eval import require, valid_hash


REVISION = "3edcfdf89b56dbe6a395ff29f9c29489e03d1321"
REPOSITORY = "https://hf-mirror.com/datasets/FluidInference/musan"
UPSTREAM = "https://www.openslr.org/17/"
FOLDER = "noise/sound-bible"
MEMBER = re.compile(r"noise-sound-bible-\d{4}")
LICENSES = {"Attribution 3.0", "Public Domain"}
MAX_WAV_BYTES = 20 * 1024 * 1024
SCOPE = "private candidate listening; human review and cross-source checks pending"


def attributions(raw):
    result = {}
    for block in re.split(r"(?m)^=+\s*$", raw.decode("utf-8")):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        name, *details = lines
        if re.fullmatch(r"[A-Za-z0-9][\w.-]*-SoundBible\.com-\d+\.(?:wav|mp3)", name):
            continue
        require(MEMBER.fullmatch(name) and name not in result, "Unexpected or repeated SoundBible attribution")
        licences = {line.removeprefix("License:").strip() for line in details if line.startswith("License:")}
        authors = {line.removeprefix("Recorded by").strip() for line in details if line.startswith("Recorded by ")}
        sources = [line for line in details if re.fullmatch(r"https?://soundbible\.com/\d+-[^\s/]+\.html", line)]
        titles = [line.removeprefix("Title:").strip() for line in details if line.startswith("Title:")]
        if not titles and details and not details[0].startswith(("License:", "Recorded by ", "http", "About:")):
            titles = [details[0]]
        if len(licences) == len(authors) == len(sources) == 1 and len(titles) <= 1 and licences <= LICENSES:
            author, = authors
            licence, = licences
            source_id = sources[0].rsplit("/", 1)[1].split("-", 1)[0]
            result[name] = dict(recorded_by=author, declared_license=licence, original_url=sources[0],
                                source_recording=f"soundbible:{source_id}", title=titles[0] if titles else None)
        else:
            result[name] = None
    return result


def pointer(raw):
    header, oid, size_line = raw.decode("ascii").splitlines()
    require(oid.startswith("oid sha256:") and re.fullmatch(r"size \d+", size_line), "Invalid SoundBible LFS fields")
    digest = oid.removeprefix("oid sha256:")
    size = int(size_line.removeprefix("size "))
    require(header == "version https://git-lfs.github.com/spec/v1" and valid_hash(digest)
            and 44 < size <= MAX_WAV_BYTES, "Invalid bounded SoundBible WAV pointer")
    return digest, size


def acquire(item, listening):
    url = f"{REPOSITORY}/resolve/{REVISION}/{item['mirror_path']}"
    for attempt in range(3):
        try:
            with urlopen(url, timeout=25) as response:
                payload = response.read(item["bytes"] + 1)
            break
        except (URLError, TimeoutError) as error:
            if attempt == 2:
                return dict(mirror_path=item["mirror_path"], error=type(error).__name__)
    require(len(payload) == item["bytes"] and sha256(payload).hexdigest() == item["mirror_sha256"],
            "WAV differs from its pinned Git LFS pointer")
    with wave.open(BytesIO(payload), "rb") as audio:
        channels, width, rate, frames = audio.getparams()[:4]
        require((channels, width, rate) == (1, 2, 16000) and frames > 0, "Unexpected SoundBible audio geometry")
        pcm = audio.readframes(frames)
    require(len(pcm) == frames * width, "Incomplete SoundBible PCM")
    # Write PCM only, so metadata cannot reveal the recording identity to the reviewers.
    audio_id = token_hex(10)
    with wave.open(str(listening / f"{audio_id}.wav"), "wb") as output:
        output.setparams((channels, width, rate, frames, "NONE", "not compressed"))
        output.writeframes(pcm)
    return dict(item, case_id=audio_id, samples=frames, pcm_sha256=sha256(pcm).hexdigest())


def _git(mirror, *args):
    return subprocess.check_output(["git", "-C", str(mirror), *args])


def review_items(receipt):
    return [dict(id=row["case_id"], wav=row["case_id"] + ".wav", source_root=row["source_recording"],
                 sample_rate=16000, source_channel=1, source_window=[0, row["samples"]],
                 wav_sha256=row["wav_sha256"], pcm_sha256=row["pcm_sha256"]) for row in receipt["clips"]]


def issue_reviews(out, receipt):
    require(receipt["scope"] == SCOPE and receipt["approved_exposure_seconds"] == 0,
            "Only provisional MUSAN listening sources can be issued")
    listening = out / "listening"
    for row in receipt["clips"]:
        require(re.fullmatch(r"[a-f0-9]{20}", row["case_id"]), "Unexpected anonymous case ID")
        wav = (listening / f"{row['case_id']}.wav").read_bytes()
        with wave.open(BytesIO(wav), "rb") as audio:
            require(audio.getparams()[:4] == (1, 2, 16000, row["samples"]), "Anonymous audio geometry changed")
            pcm = audio.readframes(row["samples"])
        require(sha256(pcm).hexdigest() == row["pcm_sha256"], "Anonymous PCM differs from acquisition")
        row["wav_sha256"] = sha256(wav).hexdigest()
    packet = (json.dumps(receipt, indent=2) + "\n").encode()
    (out / "source-receipts.json").write_bytes(packet)
    digest = sha256(packet).hexdigest()
    items = review_items(receipt)
    fields = ("id", "wav", "pcm_sha256", "sample_rate", "source_window")
    for reviewer in ("review-a", "review-b"):
        order = sorted(items, key=lambda row: sha256(f"{reviewer}:{row['id']}".encode()).digest())
        entries = [dict({key: row[key] for key in fields}, decision="pending", retained_windows=[]) for row in order]
        (listening / f"{reviewer}.json").write_text(
            json.dumps(dict(observer_id="", source_receipt_sha256=digest, entries=entries), indent=2) + "\n",
            encoding="utf-8")


def prepare(mirror, out):
    licence_raw = _git(mirror, "show", f"{REVISION}:{FOLDER}/LICENSE")
    licenses = attributions(licence_raw)
    paths = _git(mirror, "ls-tree", "-r", "--name-only", REVISION, FOLDER).decode().splitlines()
    items, omitted, sources = [], [], set()
    for path in paths:
        if not path.endswith(".wav"):
            continue
        name = Path(path).stem
        require(MEMBER.fullmatch(name), "Unexpected mirror WAV path")
        source = licenses.get(name)
        if source is None or source["source_recording"] in sources:
            reason = "incomplete_attribution" if source is None else "repeated_source_recording"
            omitted.append(dict(mirror_path=path, reason=reason))
            continue
        digest, size = pointer(_git(mirror, "show", f"{REVISION}:{path}"))
        items.append(dict(**source, mirror_path=path, mirror_sha256=digest, bytes=size))
        sources.add(source["source_recording"])
    require(items and len(items) <= 100 and sum(row["bytes"] for row in items) <= 32 * 1024 * 1024,
            "Unexpected SoundBible packet size")
    out.mkdir()
    listening = out / "listening"
    listening.mkdir()
    (out / "SoundBible-LICENSE.txt").write_bytes(licence_raw)
    with ThreadPoolExecutor(max_workers=3) as pool:
        acquired = list(pool.map(lambda row: acquire(row, listening), items))
    by_pcm, clips = set(), []
    for row in acquired:
        if "error" in row:
            omitted.append(row)
        elif row["pcm_sha256"] in by_pcm:
            (listening / f"{row['case_id']}.wav").unlink()
            omitted.append(dict(mirror_path=row["mirror_path"], reason="repeated_pcm"))
        else:
            by_pcm.add(row["pcm_sha256"])
            clips.append(row)
    require(clips, "No licensed listening clips were acquired")
    receipt = dict(scope=SCOPE, upstream=UPSTREAM, mirror=REPOSITORY, revision=REVISION,
                   license_sha256=sha256(licence_raw).hexdigest(), acquired_clips=len(clips),
                   acquired_samples=sum(row["samples"] for row in clips),
                   declared_license_counts=dict(Counter(row["declared_license"] for row in clips)),
                   approved_exposure_seconds=0, clips=clips, omitted=omitted)
    issue_reviews(out, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.mirror, args.out)


if __name__ == "__main__":
    main()
