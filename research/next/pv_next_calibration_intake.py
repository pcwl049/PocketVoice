"""R06 metadata-only eligibility, no audio/labels access. Run from repository root."""
import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from hashlib import sha256
import json
import re
from pathlib import Path
import sys

from pv_next_decisions import clusters, read_json
from pv_next_eval import load_jsonl, require, utc_time, valid_hash, validate_manifest

ARMS = (0, 60000, 180000, 300000)

SCHEMA = "r06.metadata.v1"
PURPOSES = {"development": "offline_development", "calibration": "offline_calibration",
            "confirmation": "offline_confirmation"}
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", re.ASCII)
DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", re.ASCII
)
COMMON = {"id", "role", "speaker", "group", "recording", "source_revision", "audio_identity",
          "root_recording", "root_start_ms", "root_end_ms", "start", "end", "session",
          "session_end", "evidence"}
EXTRA = {"development": set(), "calibration": {"retained_ms", "allowed_memory_cutoff",
         "label_visibility"}, "confirmation": {"allowed_memory_cutoff", "label_visibility"}}
MAX_METADATA_BYTES = 16 * 1024 * 1024

class Refusal(ValueError):
    """Safe refusal code."""

def matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None

def timestamp(value):
    result = instant(value) if matches(TIMESTAMP, value) and not value.endswith("-00:00") else None
    if result is None:
        raise Refusal("invalid_timestamp")
    try:
        return result.astimezone(timezone.utc), result
    except (OverflowError, ValueError):
        raise Refusal("invalid_timestamp") from None

def parse_metadata(raw):
    """Validate explicit assertions, never verify evidence or resolve references."""
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise Refusal("duplicate_json_key")
        return obj
    def nonfinite(_):
        raise Refusal("invalid_json_constant")
    if not 0 < len(raw) <= MAX_METADATA_BYTES:
        raise Refusal("metadata_size")
    try:
        rows = [json.loads(line, object_pairs_hook=unique, parse_constant=nonfinite)
                for line in raw.decode("utf-8").splitlines()]
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, Refusal):
            raise
        raise Refusal("invalid_jsonl") from None
    if len(rows) < 2 or rows.pop(0) != {"schema": SCHEMA}:
        raise Refusal("unsupported_schema")
    ids, audio_identities = set(), set()
    spans, origins, recordings, sessions, refs = defaultdict(list), {}, {}, {}, {}
    source_groups = {}
    ms = timedelta(milliseconds=1)
    for row in rows:
        role = row.get("role") if type(row) is dict else None
        if type(role) is not str or role not in PURPOSES:
            raise Refusal("unrecognized_role")
        script = role == "calibration" and row.get("label_visibility") == "verified_script"
        expected_fields = COMMON | EXTRA[role]
        if script:
            expected_fields |= {"label_available_at"}
        if set(row) != expected_fields:
            raise Refusal("row_field_set")
        identifiers = ("id", "speaker", "group", "recording", "source_revision", "root_recording", "session")
        if not all(matches(TOKEN, row[key]) for key in identifiers) or not matches(DIGEST, row["audio_identity"]):
            raise Refusal("invalid_identity")
        if row["id"] in ids:
            raise Refusal("duplicate_id")
        ids.add(row["id"])
        if row["audio_identity"] in audio_identities:
            raise Refusal("duplicate_audio_identity")
        audio_identities.add(row["audio_identity"])
        (a, local_a), (b, local_b), (end, _) = map(timestamp, (row["start"], row["end"], row["session_end"]))
        if not a < b <= end or (local_a.date(), local_a.utcoffset()) != (local_b.date(), local_b.utcoffset()):
            raise Refusal("invalid_recording_interval")
        left, right = row["root_start_ms"], row["root_end_ms"]
        if type(left) is not int or type(right) is not int or not 0 <= left < right < 2**53:
            raise Refusal("invalid_root_interval")
        if b - a != (right - left) * ms:
            raise Refusal("invalid_root_interval")
        root, rec, session = (row[k] for k in ("root_recording", "recording", "session"))
        start0, left0, role0 = origins.setdefault(root, (a, left, role))
        if a - start0 != (left - left0) * ms or role != role0 or recordings.setdefault(rec, root) != root:
            raise Refusal("inconsistent_root")
        if sessions.setdefault(session, (end, role)) != (end, role):
            raise Refusal("inconsistent_session")
        if any(source_groups.setdefault((kind, key), row["group"]) != row["group"]
               for kind, key in (("root", root), ("session", session))):
            raise Refusal("split_source_dependency_group")
        spans[root].append((left, right))
        expected = {"purpose_rights": dict(role=role, purpose=PURPOSES[role], source_revision=row["source_revision"]),
                    "recording_date": dict(recording=rec, date=local_a.date().isoformat(), offset_minutes=local_a.utcoffset() // timedelta(minutes=1)),
                    "session": dict(recording=rec, session=session, session_end=row["session_end"])}
        evidence = row["evidence"]
        if type(evidence) is not dict or set(evidence) != set(expected):
            raise Refusal("evidence_field_set")
        for kind, binding in expected.items():
            ref = evidence[kind]
            # Accept the prior recording-scoped form, or a source-level rights ticket.
            if kind == "purpose_rights" and type(ref) is dict and "recording" in ref:
                binding["recording"] = rec
            fields = dict(binding, kind=kind)
            if (type(ref) is not dict or set(ref) != set(fields) | {"id", "sha256"} or
                    not matches(TOKEN, ref["id"]) or not matches(DIGEST, ref["sha256"]) or
                    any(type(ref[k]) is not type(v) or ref[k] != v for k, v in fields.items())):
                raise Refusal("evidence_binding_mismatch")
            identity = {k: v for k, v in ref.items() if kind != "purpose_rights" or k != "recording"}
            if any(refs.setdefault((k, ref[k]), identity) != identity for k in ("id", "sha256")):
                raise Refusal("evidence_reference_reuse")
        if role != "development":
            fence = timestamp(row["allowed_memory_cutoff"])[0]
            visibility = row["label_visibility"]
            if role == "confirmation":
                if visibility != "scorer_only" or fence >= a:
                    raise Refusal("confirmation_cutoff_or_label_fence")
            elif (visibility not in ("none", "verified_script") or b > fence or
                  type(row["retained_ms"]) is not int or not 0 < row["retained_ms"] <= right-left or
                  (script and timestamp(row["label_available_at"])[0] > fence)):
                raise Refusal("invalid_calibration")
        row.update(date_evidence=evidence["recording_date"]["id"], session_evidence=evidence["session"]["id"],
                   script_verified=script, authorized=True)  # qualify adapter, not a rights decision.
    for intervals in map(sorted, spans.values()):
        if any(x[1] > y[0] for x, y in zip(intervals, intervals[1:])):
            raise Refusal("overlapping_root_intervals")
    return rows

def ingress_self_test():
    def clip(i, offset):
        start, end = (f"2026-01-01T00:0{m}:00Z" for m in (offset, offset+2))
        def ref(kind, **fields):
            seed = kind if kind == "purpose_rights" else kind+i
            return dict(kind=kind, id=seed, sha256=sha256(seed.encode()).hexdigest(), **fields)
        return dict(id=i, role="development", speaker="s", group="g", recording=i, source_revision="v1",
                    audio_identity=sha256(i.encode()).hexdigest(), root_recording="root", root_start_ms=offset*60000, root_end_ms=(offset+2)*60000,
                    start=start, end=end, session=i, session_end=end, evidence={
                        "purpose_rights": ref("purpose_rights", role="development", purpose=PURPOSES["development"], source_revision="v1"),
                        "recording_date": ref("recording_date", recording=i, date="2026-01-01", offset_minutes=0),
                        "session": ref("session", recording=i, session=i, session_end=end)})
    def payload(*rows, schema=SCHEMA):
        return "\n".join(map(json.dumps, ({"schema": schema}, *rows))).encode()
    a, b = clip("a", 0), clip("b", 2)
    assert len(parse_metadata(payload(a, b))) == 2
    bad_type, bad_binding, bad_ref = (clip("b", 2) for _ in range(3))
    bad_type["evidence"]["recording_date"]["offset_minutes"] = False
    bad_binding["source_revision"] = bad_binding["evidence"]["purpose_rights"]["source_revision"] = "v2"
    bad_ref["evidence"]["session"]["id"] = a["evidence"]["purpose_rights"]["id"]
    repeated = dict(b, audio_identity=a["audio_identity"], speaker="other", group="other",
                    root_recording="other")
    negatives = ((payload(a, schema="unknown"), "unsupported_schema"), (payload(a, bad_type), "evidence_binding_mismatch"),
                 (payload(dict(a, reference_text_path="placeholder")), "row_field_set"),
                 (payload(a, clip("b", 1)), "overlapping_root_intervals"),
                 (payload(a, bad_binding), "evidence_reference_reuse"), (payload(a, bad_ref), "evidence_reference_reuse"),
                 (payload(a, repeated), "duplicate_audio_identity"))
    for raw, expected in negatives:
        try:
            parse_metadata(raw)
        except Refusal as exc:
            assert str(exc) == expected
        else:
            raise AssertionError(expected)
    return 1 + len(negatives)

def instant(value):
    try:
        result = datetime.fromisoformat(value)
        # Aware datetime ordering uses the absolute instant. Keep the original
        # offset so the calendar-day comparison uses the recording's date.
        return result if result.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None

def qualify(rows, cross_day=True, *, require_elapsed_day=False, strict_intake=False):
    """Input: steward-reviewed metadata only; IDs canonical across sources.
    Roles: development, calibration, confirmation. Same held-out speaker/group
    pairs calibration to confirmation. Groups are connected components including
    aliases and dialogue partners. start/end and all cutoffs are absolute times.
    Never return audio or label paths. A pass is metadata consistency only.
    """
    def named(record, key):
        value = record.get(key)
        return isinstance(value, str) and bool(value.strip())

    groups = defaultdict(set)
    for r in rows:
        if not isinstance(r, dict) or not all(named(r, k) for k in ("speaker", "group", "role")):
            return {}, "missing_identity"
        if r["role"] not in {"development", "calibration", "confirmation"}:
            return {}, "unrecognized_role"
        groups[r["speaker"]].add(r["group"])
    if any(len(g) != 1 for g in groups.values()):
        return {}, "speaker_group_alias"
    dev = {r["group"] for r in rows if r["role"] == "development"}
    held = [r for r in rows if r["role"] in ("calibration", "confirmation")]
    if any(r["group"] in dev for r in held):
        return {}, "development_group_leak"
    if any(not named(r, "id") for r in held) or len({r["id"] for r in held}) != len(held):
        return {}, "duplicate_or_missing_id"
    for key in ("id", "audio_identity", "recording"):
        known_dev = {r[key] for r in rows if r["role"] == "development" and named(r, key)}
        if any(named(r, key) and r[key] in known_dev for r in held):
            return {}, "development_asset_leak"
    output = {}
    results = [r for r in held if r["role"] == "confirmation"]
    def times(r):
        return instant(r.get("start")), instant(r.get("end"))
    def metadata(r):
        a,b = times(r)
        return bool(a and b and a < b and a.date() == b.date()
                    and all(named(r, key) for key in ("session", "session_evidence", "date_evidence",
                                                       "recording", "audio_identity")))
    if not all(metadata(r) and r.get("authorized") is True and r.get("label_visibility") == "scorer_only"
               for r in results):
        return {}, "confirmation_provenance_or_label_fence"
    if len({r["audio_identity"] for r in results}) != len(results):
        return {}, "duplicate_confirmation_audio"
    for speaker in sorted({r["speaker"] for r in results}):
        targets = [r for r in results if r["speaker"] == speaker]
        cutoff = min(times(t)[0] for t in targets)
        sealed_cutoffs = [instant(t.get("allowed_memory_cutoff")) for t in targets]
        sealed = min(sealed_cutoffs) if all(sealed_cutoffs) else None
        candidate = [r for r in held if r["role"] == "calibration" and r["speaker"] == speaker]
        seen = {r["audio_identity"] for r in results}
        valid = []
        valid_metadata = (r for r in candidate if metadata(r) and r.get("authorized") is True)
        for r in sorted(valid_metadata, key=lambda r: (times(r)[0], r["id"])):
            a,b = times(r)
            fence = instant(r.get("allowed_memory_cutoff"))
            if not fence or not (a < b <= fence < cutoff) or (cross_day and b.date() >= cutoff.date()):
                continue
            if strict_intake and (not sealed or fence > sealed):
                continue
            if require_elapsed_day:
                session_end = instant(r.get("session_end"))
                if (not sealed or not session_end or not (b <= session_end <= sealed < cutoff)
                        or fence > sealed or cutoff - session_end < timedelta(days=1)):
                    continue
            if any(r["recording"] == t["recording"] or r["session"] == t["session"] for t in results):
                continue
            count = r.get("retained_ms")
            span = b - a
            span_ms = span // timedelta(milliseconds=1)
            if type(count) is not int or not 0 < count <= span_ms:
                continue
            if r.get("label_visibility") == "verified_script":
                lab = instant(r.get("label_available_at"))
                if not lab or lab > fence or r.get("script_verified") is not True:
                    continue
            elif r.get("label_visibility") != "none":
                continue
            if r["audio_identity"] in seen or any(a < y and x < b for _,_,x,y in valid):
                continue
            seen.add(r["audio_identity"])
            valid.append((r["id"], count, a, b))
        valid.sort(key=lambda v: (v[2],v[0]))
        available = sum(v[1] for v in valid)
        output[speaker] = {arm: None for arm in ARMS}
        for arm in ARMS:
            if available < arm:
                continue
            budget = arm
            prefix = []
            for clip, count, _, _ in valid:
                if not budget:
                    break
                take = min(count, budget)
                prefix.append((clip, take))
                budget -= take
            output[speaker][arm] = prefix
    return output, "metadata_only" if output else "no_confirmation"

def self_test():
    a = dict(role="calibration", speaker="s", group="g", id="a", session="s1",
             session_evidence="steward", date_evidence="steward", recording="r1",
             audio_identity="h1", start="2026-01-01T12:00Z", end="2026-01-01T12:05Z",
             allowed_memory_cutoff="2026-01-01T12:05Z", session_end="2026-01-01T12:05Z", authorized=True,
             retained_ms=300000, label_visibility="none")
    b = dict(a, role="confirmation", id="b", session="s2", recording="r2", audio_identity="h2",
             start="2026-01-02T12:00Z", end="2026-01-02T12:05Z", label_visibility="scorer_only")
    assert qualify([a,b])[0]["s"] == {arm: [("a",arm)] if arm else [] for arm in ARMS}
    variants = ({"session":"s2"}, {"recording":"r2"}, {"audio_identity":"h2"},
                {"session_evidence":None}, {"date_evidence":None}, {"authorized":False},
                {"allowed_memory_cutoff":None}, {"allowed_memory_cutoff":b["start"]},
                {"end":"2026-01-03T12:00Z"},
                {"start":"2026-01-02T10:00Z","end":"2026-01-02T10:05Z",
                 "allowed_memory_cutoff":"2026-01-02T11:00Z"},
                {"label_visibility":"scorer_only"},
                {"label_visibility":"verified_script", "script_verified":True,
                 "label_available_at": b["start"]})
    for update in variants:
        assert qualify([dict(a, **update), b])[0]["s"] == {arm: None if arm else [] for arm in ARMS}, update
    assert qualify([dict(a, retained_ms=180000),b])[0]["s"][300000] is None
    assert qualify([a,b,dict(a,role="development",speaker="alias")])[1] == "development_group_leak"
    assert qualify([a,dict(b,group="g2")])[1] == "speaker_group_alias"
    assert qualify([a,a,b])[1] == "duplicate_or_missing_id"
    assert qualify([a,dict(b,label_visibility="none")])[1] == "confirmation_provenance_or_label_fence"
    assert qualify([a,dict(b,authorized=False)])[1] == "confirmation_provenance_or_label_fence"
    assert qualify([a,b,dict(b,id="b-alias")])[1] == "duplicate_confirmation_audio"
    assert qualify([a])[1] == "no_confirmation"
    verified = dict(a,label_visibility="verified_script",script_verified=True,label_available_at=a["end"])
    assert qualify([verified,b])[0]["s"][300000] == [("a",300000)]
    same_day = dict(b, start="2026-01-01T23:55+08:00", end="2026-01-01T23:59+08:00")
    previous = dict(a, start="2026-01-01T21:00+08:00", end="2026-01-01T21:05+08:00",
                    allowed_memory_cutoff="2026-01-01T21:05+08:00")
    assert qualify([previous,same_day], cross_day=False)[0]["s"][300000] == [("a",300000)]
    assert qualify([previous,same_day])[0]["s"][60000] is None
    next_day = dict(b, start="2026-01-02T00:05+08:00", end="2026-01-02T00:15+08:00")
    # The two sessions are on different local days but the same UTC day.
    assert qualify([previous,next_day])[0]["s"][300000] == [("a",300000)]
    assert qualify([previous,next_day], require_elapsed_day=True)[0]["s"][60000] is None
    full_day = dict(b, start="2026-01-02T12:05Z", end="2026-01-02T12:15Z")
    assert qualify([a,full_day], require_elapsed_day=True)[0]["s"][300000] == [("a",300000)]
    just_short = dict(full_day, start="2026-01-02T12:04:59Z")
    assert qualify([a,just_short], require_elapsed_day=True)[0]["s"][60000] is None
    assert qualify([a,b,dict(a,role="development",speaker="alias",group="dev")])[1] == "development_asset_leak"
    assert qualify([a,dict(b,role="confirmaton")])[1] == "unrecognized_role"
    assert qualify([a,dict(b,id=["alias"])])[1] == "duplicate_or_missing_id"
    assert qualify([a,dict(b,audio_identity=["h2"])])[1] == "confirmation_provenance_or_label_fence"
    late_end = dict(a,session_end="2026-01-01T12:05:01Z")
    assert qualify([late_end,full_day], require_elapsed_day=True)[0]["s"][60000] is None
    assert qualify([a,dict(full_day,allowed_memory_cutoff=None)],
                   require_elapsed_day=True)[0]["s"][60000] is None
    first = dict(a, end="2026-01-01T12:00:01.001Z", retained_ms=1001)
    second = dict(a, id="a2", audio_identity="h3", start="2026-01-01T12:00:01.001Z",
                  end="2026-01-01T12:01:00Z", retained_ms=58999)
    assert qualify([first,second,b])[0]["s"][60000] == [("a",1001),("a2",58999)]
    return 35

def run_metadata(path):
    refusal = {"schema": SCHEMA, "status": "refused"}
    try:
        if not path.is_file():
            raise Refusal("metadata_unreadable")
        with path.open("rb") as stream:
            raw = stream.read(MAX_METADATA_BYTES + 1)
        rows = parse_metadata(raw)
    except (OSError, Refusal) as exc:
        return dict(refusal, reason=str(exc) if isinstance(exc, Refusal) else "metadata_unreadable"), 2
    receipts = {"schema": SCHEMA, "metadata_sha256": sha256(raw).hexdigest(), "rows": len(rows),
                "status": "technical_metadata_only", "evidence_verification": "structural_bindings_only_not_independently_verified"}
    groups = {row["speaker"]: row["group"] for row in rows}
    for name, cross_day, elapsed_day in (("cross_session", False, False), ("cross_day", True, False),
                                        ("cross_day_minimum_24h", True, True)):
        included, status = qualify(rows, cross_day=cross_day, require_elapsed_day=elapsed_day, strict_intake=True)
        if status != "metadata_only":
            return dict(refusal, reason=status), 2
        receipts[name] = {
            "status": status,
            "eligible_by_ms": {arm: sum(arms[arm] is not None for arms in included.values()) for arm in ARMS},
            "connected_groups_by_ms": {
                arm: len({groups[speaker] for speaker, arms in included.items() if arms[arm] is not None})
                for arm in ARMS
            },
        }
    return receipts, 0


def confirmation_cohort(metadata_path, manifest_path, budget_ms, *, expected_path=None):
    """Bind the sealed cross-day cohort without opening audio or references."""
    require(type(budget_ms) is int and budget_ms in ARMS[1:], "Choose one nonzero calibration arm")
    with metadata_path.open("rb") as stream:
        raw = stream.read(MAX_METADATA_BYTES + 1)
    rows = parse_metadata(raw)
    allocations, status = qualify(rows, require_elapsed_day=True, strict_intake=True)
    require(status == "metadata_only", f"D-adapt metadata refused: {status}")
    metadata = {row["id"]: row for row in rows if row["role"] == "confirmation"}
    indexed, split_hash = validate_manifest(list(load_jsonl(manifest_path)))
    targets = {uid: row for uid, row in indexed.items()
               if row["research_role"] == "D-adapt" and row["split"] == "confirmation"}
    require(targets and targets.keys() == metadata.keys(), "D-adapt confirmation membership mismatch")
    components = clusters(indexed)
    groups_by_component = {}
    for uid, row in targets.items():
        entry = metadata[uid]
        speaker = entry["speaker"]
        group = entry["group"]
        require(groups_by_component.setdefault(components[uid], group) == group,
                "D-adapt source component split across metadata groups")
        require(row["true_speaker_id"] in (speaker, [speaker]) and row["split_group_id"] == group
                and row["original_recording_id"] == entry["root_recording"]
                and row["session_id"] == entry["session"] and row["audio_sha256"] == entry["audio_identity"]
                and row["upstream_revision"] == entry["source_revision"],
                f"{uid}: D-adapt source identity mismatch")
        require(Fraction(1000 * row["start_sample"], row["sample_rate"]) == entry["root_start_ms"]
                and Fraction(1000 * row["end_sample"], row["sample_rate"]) == entry["root_end_ms"],
                f"{uid}: D-adapt source window mismatch")
        require(row["recorded_at"] is not None and row["allowed_memory_cutoff"] is not None
                and utc_time(row["recorded_at"]) == instant(entry["start"])
                and utc_time(row["allowed_memory_cutoff"]) == instant(entry["allowed_memory_cutoff"])
                and row["session_id_basis"] == entry["session_evidence"]
                and row["recording_date_evidence"] == entry["date_evidence"]
                and row["adaptation_visibility"] == "scorer_only" and valid_hash(row.get("reference_sha256")),
                f"{uid}: D-adapt time, evidence or reference binding mismatch")
        require(allocations[speaker][budget_ms] is not None,
                f"{uid}: missing eligible earlier calibration for frozen budget")
    prefixes = {speaker: budgets[budget_ms] for speaker, budgets in allocations.items()}
    allocation_sha = sha256(json.dumps(prefixes, sort_keys=True).encode("utf-8")).hexdigest()
    binding = dict(schema="r06.confirmation-binding.v1", status="technical_metadata_only",
                   metadata_sha256=sha256(raw).hexdigest(), split_hash=split_hash,
                   baseline_calibration_ms=0, candidate_calibration_ms=budget_ms,
                   calibration_allocation_sha256=allocation_sha,
                   confirmation_ids=sorted(targets), speakers=len(allocations),
                   connected_groups=len(set(groups_by_component.values())))
    if expected_path is not None:
        expected, _ = read_json(expected_path)
        require(json.dumps(binding, sort_keys=True) == json.dumps(expected, sort_keys=True),
                "D-adapt confirmation differs from the expected frozen binding")
    return binding, metadata, prefixes, targets


def bind_confirmation(metadata_path, manifest_path, budget_ms, *, expected_path=None):
    binding, _, _, _ = confirmation_cohort(metadata_path, manifest_path, budget_ms, expected_path=expected_path)
    return binding


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    flags = parser.add_mutually_exclusive_group(required=True)
    flags.add_argument("--metadata", type=Path, help="Local strict r06.metadata.v1 JSONL")
    flags.add_argument("--self-test", action="store_true", help="Synthetic checks only; no manifests")
    parser.add_argument("--confirmation-manifest", type=Path, help="Scorer-side D-adapt manifest metadata")
    parser.add_argument("--budget-ms", type=int, choices=ARMS[1:])
    parser.add_argument("--expected-binding", type=Path, help="Previously frozen scorer-side binding")
    args = parser.parse_args()
    if args.confirmation_manifest is not None or args.budget_ms is not None or args.expected_binding is not None:
        if not args.metadata or args.confirmation_manifest is None or args.budget_ms is None:
            parser.error("Binding requires --metadata, --confirmation-manifest and --budget-ms")
        try:
            result = bind_confirmation(args.metadata, args.confirmation_manifest, args.budget_ms,
                                       expected_path=args.expected_binding)
            code = 0
        except (OSError, ValueError, OverflowError) as exc:
            result, code = {"status": "refused", "reason": str(exc)}, 2
    else:
        result, code = (run_metadata(args.metadata) if args.metadata else
                        ({"synthetic_assertions": self_test() + ingress_self_test()}, 0))
    print(json.dumps(result))
    sys.exit(code)
