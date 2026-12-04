"""Offline R01 manifest validation and transcription scoring (standard library only).

JSONL manifest: section 6.4 fields, plus split and original_audio_sha256.
IDs for originals/speakers/sessions/dialogues must be canonical across datasets;
true_speaker_id can be a list for multiple known participants. chapter_id is
metadata, not a session. This command does not establish that supplied provenance
is truthful or support exposing confirmation references to adaptation.

make-splits validates an existing assignment, emits its canonical split hash
and member IDs, and never creates files. Row split_hash may be null until frozen.
score also requires a frozen --split-hash and per-row reference_sha256; reference
files are UTF-8 under --reference-root. Prediction JSONL contains exactly
utterance_id, audio_sha256 and raw_text (empty valid, omitted invalid).
Output contains transcripts; keep it in the authorized evaluation environment.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import unicodedata as ud
from urllib.parse import urlsplit

RULES = {
    "version": "pv-r01-zh-en-v1",
    "unicode_version": ud.unidata_version,
    "normalization": "NFKC, casefold, then NFKC; punctuation/space delimit words",
    "CER": "one token per Han character or Latin/digit code point",
    "WER": "Latin/digit words; any emitted Han character remains an error token",
    "MER": "one token per Han character, one per Latin/digit word",
    "unsupported": "reject unsupported letters, numbers, marks and controls; symbols delimit words",
    "alignment_tie_order": ["diagonal", "deletion", "insertion"],
}

SPLITS = {"train", "development", "confirmation", "regression"}
GROUPS = {"D-regression", "D-dev", "D-core", "D-terms", "D-adapt", "D-stream", "D-negative", "D-device"}
TEXT = (
    "dataset_name upstream_url upstream_revision license_snapshot archive_name source_split "
    "utterance_id original_recording_id split_group_id original_format speaking_style input_device "
    "acoustic_condition reference_text_path reference_version annotation_method qc_status "
    "research_role adaptation_visibility split"
).split()
OPTIONAL_TEXT = (
    "parent_recording_id dialogue_pair_id chapter_id session_id session_id_basis recorded_at "
    "recording_date_evidence allowed_memory_cutoff"
).split()
HASH = re.compile(r"[a-f0-9]{64}\Z")
POS_INT = ("sample_rate", "channels", "end_sample")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def clean(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def valid_hash(value):
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def utc_time(value):
    parsed = dt.datetime.fromisoformat(value)
    require(parsed.tzinfo is not None and parsed.utcoffset() is not None,
            "timestamps must have an explicit UTC offset")
    return parsed


def duplicate_keys(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result, f"duplicate JSON field {k}")
        result[k] = v
    return result


def invalid_constant(token):
    raise ValueError(f"nonstandard JSON constant {token}")


def load_jsonl(path):
    with path.open(encoding="utf-8") as file:
        yield from parse_jsonl(file, path.name)


def parse_jsonl(lines, source):
    for i, line in enumerate(lines, 1):
        try:
            row = json.loads(line, object_pairs_hook=duplicate_keys, parse_constant=invalid_constant)
            require(isinstance(row, dict), "expected a JSON object")
        except ValueError as exc:
            raise ValueError(f"{source}:{i}: {exc}") from exc
        yield row


def validate_row(row):
    for key in TEXT:
        require(clean(row.get(key)), f"{key}: expected nonempty trimmed text")
    for key in OPTIONAL_TEXT:
        require(key in row and (row[key] is None or clean(row[key])), f"{key}: expected text or explicit null")
    for key in ("archive_sha256", "audio_sha256", "original_audio_sha256"):
        require(valid_hash(row.get(key)), f"{key}: expected lowercase SHA-256")
    require("split_hash" in row and (row["split_hash"] is None or valid_hash(row["split_hash"])),
            "split_hash: expected SHA-256 or explicit null")
    require("reference_sha256" not in row or valid_hash(row["reference_sha256"]),
            "reference_sha256: expected SHA-256")
    source = urlsplit(row["upstream_url"])
    local_capture = row["dataset_name"] == "approved_capture" and re.fullmatch(
        r"urn:pocketvoice:capture:[a-z0-9]+(?:-[a-z0-9]+)*", row["upstream_url"]
    )
    require(local_capture or (source.scheme in {"http", "https"} and source.hostname),
            "upstream_url: expected HTTP(S) URL or an approved_capture batch URN")
    for key in POS_INT:
        require(type(row.get(key)) is int and row[key] > 0, f"{key}: expected positive integer")
    start, end = row.get("start_sample"), row["end_sample"]
    require(type(start) is int and 0 <= start < end, "invalid sample coverage")
    duration = row.get("duration_ms")
    require(type(duration) in {float, int} and duration > 0 and math.isfinite(duration),
            "duration_ms: expected positive finite number")
    require(abs((end - start) * 1000 / row["sample_rate"] - duration) <= 1,
            "duration_ms disagrees with sample interval by more than 1 ms")
    require(row["research_role"] in GROUPS and row["split"] in SPLITS, "unknown research_role or split")
    require((row["research_role"] == "D-regression") == (row["split"] == "regression"),
            "D-regression samples must stay in the regression split")
    require(row["research_role"] != "D-core" or row["split"] == "confirmation",
            "D-core samples must stay in the confirmation split")
    speakers = row.get("true_speaker_id")
    speakers = [speakers] if isinstance(speakers, str) else speakers
    require(isinstance(speakers, list) and speakers and all(clean(s) for s in speakers)
            and len(speakers) == len(set(speakers)), "true_speaker_id: expected known canonical speaker ID(s)")
    tags = row.get("language_tags")
    require(isinstance(tags, list) and all(clean(t) for t in tags) and len(tags) == len(set(tags)),
            "language_tags: expected list of unique language tags")
    for value, evidence in (("session_id", "session_id_basis"), ("recorded_at", "recording_date_evidence")):
        require((row[value] is None) == (row[evidence] is None), f"{value} and {evidence} must appear together")
    if row["recorded_at"] is not None:
        utc_time(row["recorded_at"])
    if row["allowed_memory_cutoff"] is not None:
        require(row["recorded_at"] is not None and utc_time(row["allowed_memory_cutoff"]) <=
                utc_time(row["recorded_at"]), "memory cutoff must not follow the recording")
    return sorted(speakers)


def validate_manifest(rows):
    indexed = {}
    seen = {}
    recording_links = {}
    require(rows, "empty manifest")
    for index, row in enumerate(rows, 1):
        try:
            speakers = validate_row(row)
            uid = row["utterance_id"]
            require(uid not in indexed, f"duplicate utterance_id: {uid}")
            indexed[uid] = row
            original = row["original_recording_id"]
            source_digest = row["original_audio_sha256"]
            require(recording_links.setdefault(original, source_digest) == source_digest,
                    "an original_recording_id has conflicting original_audio_sha256 values")
            # Parent IDs and originals share a namespace; digest checks also find ID aliases.
            identities = [
                ("recording", original),
                ("recording", row["parent_recording_id"]),
                ("digest", source_digest),
                ("digest", row["audio_sha256"]),
                ("session", row["session_id"]),
                ("dialogue", row["dialogue_pair_id"]),
                ("split_group", row["split_group_id"]),
                *(("speaker", speaker) for speaker in speakers),
            ]
            for kind, key in identities:
                if key is not None:
                    previous_split, previous_uid = seen.setdefault((kind, key), (row["split"], uid))
                    require(previous_split == row["split"],
                            f"{kind} leakage: {previous_uid} ({previous_split}) vs {uid} ({row['split']})")
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"manifest row {index}: {exc}") from exc
    declared = {row["split_hash"] for row in rows}
    canonical = [{**row, "split_hash": None} for _, row in sorted(indexed.items())]
    for row in canonical:
        if isinstance(row["true_speaker_id"], list):
            row["true_speaker_id"] = sorted(row["true_speaker_id"])
        row["language_tags"] = sorted(row["language_tags"])
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":"),
                                      ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest()
    require(declared in ({None}, {digest}), "row split_hash values disagree with canonical manifest hash")
    return indexed, digest


def han(char):
    return ud.name(char, "").startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))


def normalize(raw, metric):
    require(isinstance(raw, str), "transcript must be a string")
    require(metric in {"CER", "WER", "MER"}, "unknown metric")
    tokens = []
    word = ""
    normalized = ud.normalize("NFKC", ud.normalize("NFKC", raw).casefold())

    def flush():
        nonlocal word
        if word:
            tokens.extend(list(word) if metric == "CER" else [word])
            word = ""

    for char in normalized:
        category = ud.category(char)
        if han(char):
            flush()
            tokens.append(char)
        elif (category.startswith("L") and ud.name(char, "").startswith("LATIN ")) or char in "0123456789":
            word += char
        elif char.isspace() or category[0] in "PSZ" or char in ("\u200d", "\ufe0e", "\ufe0f"):
            flush()
        else:
            raise ValueError(f"unsupported transcript character U+{ord(char):04X}")
    flush()
    return tokens


def edits(reference, hypothesis):
    """Return (substitutions, deletions, insertions) for unit-cost Levenshtein."""
    prev = [(0, 0, j) for j in range(len(hypothesis) + 1)]
    for i, a in enumerate(reference, 1):
        curr = [(0, i, 0)]
        for j, b in enumerate(hypothesis, 1):
            s, d, ins = prev[j - 1]
            diagonal = (s + (a != b), d, ins)
            s, d, ins = prev[j]
            deletion = (s, d + 1, ins)
            s, d, ins = curr[j - 1]
            insertion = (s, d, ins + 1)
            curr.append(min((diagonal, deletion, insertion), key=sum))
        prev = curr
    return prev[-1]


def reference_text(root, row):
    require(valid_hash(row.get("reference_sha256")), "frozen reference_sha256 is required for scoring")
    relative = Path(row["reference_text_path"])
    require(not relative.is_absolute() and not relative.drive and ".." not in relative.parts,
            "reference path must be relative and stay under reference root")
    path = (root / relative).resolve(strict=True)
    require(path.is_relative_to(root), "reference path escaped reference root")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == row["reference_sha256"], "reference_sha256 mismatch")
    return data.decode("utf-8")


def score(indexed, predictions, reference_root):
    require(indexed, "no items for the selected split/role")
    by_id = {}
    for p in predictions:
        require(set(p) == {"utterance_id", "audio_sha256", "raw_text"}, "unexpected prediction schema")
        uid = p["utterance_id"]
        require(clean(uid) and uid in indexed and uid not in by_id, "unknown or duplicate prediction ID")
        require(p["audio_sha256"] == indexed[uid]["audio_sha256"], f"{uid}: prediction audio_sha256 mismatch")
        require(isinstance(p["raw_text"], str), f"{uid}: raw_text must be a string")
        by_id[uid] = p["raw_text"]
    require(by_id.keys() == indexed.keys(), f"missing {len(indexed.keys() - by_id.keys())} predictions")
    totals = {}
    details = []
    root = reference_root.resolve(strict=True)
    require(root.is_dir(), "reference root is not a directory")
    for uid, row in sorted(indexed.items()):
        try:
            tags = frozenset(row["language_tags"])
            metric = {
                frozenset({"zh"}): "CER",
                frozenset({"en"}): "WER",
                frozenset({"zh", "en"}): "MER",
            }.get(tags)
            require(metric, "scoring language_tags must be zh, en, or zh+en")
            reference = reference_text(root, row)
            raw = by_id[uid]
            ref, hyp = normalize(reference, metric), normalize(raw, metric)
            require(ref, "reference has no scoreable units")
            has_han = any(han(t[0]) for t in ref)
            has_latin = any(ud.name(c, "").startswith("LATIN ") for t in ref for c in t)
            require((metric == "CER" and has_han) or (metric == "WER" and not has_han and has_latin)
                    or (metric == "MER" and has_han and has_latin),
                    "reference violates language_tags")
            s, d, i = edits(ref, hyp)
            counts = dict(substitutions=s, deletions=d, insertions=i, reference_units=len(ref))
            total = totals.setdefault(metric, dict.fromkeys(counts, 0))
            for key, val in counts.items():
                total[key] += val
            details.append(dict(utterance_id=uid, metric=metric, raw_text=raw,
                                reference_tokens=ref, hypothesis_tokens=hyp, **counts))
        except (OSError, ValueError) as exc:
            raise ValueError(f"scoring {uid}: {exc}") from exc
    for row in totals.values():
        row["rate"] = (row["substitutions"] + row["deletions"] + row["insertions"]) / row["reference_units"]
    return {"normalization": RULES, "metrics": totals, "utterances": details}


def add_commands(sub):
    split_parser = sub.add_parser("make-splits")
    score_parser = sub.add_parser("score")
    for command in (split_parser, score_parser):
        command.add_argument("--manifest", required=True, type=Path)
    score_parser.add_argument("--split", required=True, choices=sorted(SPLITS))
    score_parser.add_argument("--role", choices=sorted(GROUPS))
    score_parser.add_argument("--split-hash", required=True)
    score_parser.add_argument("--reference-root", required=True, type=Path)
    score_parser.add_argument("--predictions", required=True, type=Path)


def evaluate(args):
    indexed, digest = validate_manifest(list(load_jsonl(args.manifest)))
    if args.task == "make-splits":
        result = {"splits": {s: sorted(uid for uid, row in indexed.items() if row["split"] == s)
                             for s in sorted(SPLITS)}}
    else:
        require(args.split_hash == digest, "expected split hash does not match manifest")
        selected = {uid: row for uid, row in indexed.items() if row["split"] == args.split
                    and (args.role is None or row["research_role"] == args.role)}
        result = score(selected, load_jsonl(args.predictions), args.reference_root)
    return {**result, "split_hash": digest}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    add_commands(cli.add_subparsers(dest="task", required=True))
    args = cli.parse_args(argv)
    try:
        print(json.dumps(evaluate(args), sort_keys=True, allow_nan=False))
    except (OSError, ValueError, OverflowError) as exc:
        print(f"pv_next_eval: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
