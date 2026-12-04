"""Local G03 confirmation bound to frozen D-core and recorded final publication."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from random import Random
import shutil
import subprocess

from pv_next_blind_review import digest, dump, indexed, ratings
from pv_next_decisions import (clusters, confirmation_inputs, decide, final_publications, local_path,
                               read_json, receipt)
from pv_next_eval import clean, duplicate_keys, invalid_constant, require, utc_time
from pv_next_stats import bounded_cluster_ratio_interval


ARMS = ("baseline", "candidate")
REVIEWERS = ("review_a", "review_b")
STRATA = {"normal", "difficult"}
METHOD = "pooled-fixed-cluster-chernoff-two-strata-v1"
INSTRUCTIONS = ("独立试听录音，判断显示的文字是否可以原样发送。"
                "主体、动作、否定、数字与单位、关键实体及有实义的首尾需要保留。"
                "标点和等义写法可以接受。无文字为不可用。填写 true 或 false。"
                "未能判定请留 null。提交后保持评分文件不变。\n")


def inputs(policy, policy_sha, evidence, root, trace):
    require(policy["status"] == "frozen", "G03 requires frozen gate policy")
    require(type(evidence.get("schema_version")) is int and evidence["schema_version"] == 1,
            "Unsupported confirmation evidence")
    result = {"trace": trace}
    prereg, frozen, manifest, rows = confirmation_inputs(policy_sha, evidence, root, result)
    settings = prereg["g03"]
    require(settings["method"] == METHOD and type(settings["seed"]) is int, "G03 interval or seed not frozen")
    strata, strata_sha = read_json(receipt(root, settings["strata"]))
    require(set(strata) == set(rows) and set(strata.values()) == STRATA,
            "Frozen normal/difficult strata must cover exactly D-core")
    rights, rights_sha = read_json(receipt(root, settings["rights"]))
    require(rights["scope"] == "D-core blind review" and clean(rights.get("custodian_id"))
            and utc_time(rights["authorized_at"]) <= frozen
            and sorted(rights["allowed_audio_sha256"]) == sorted(row["audio_sha256"] for row in rows.values()),
            "Audio authorization differs from frozen D-core")
    publications, captures_end = final_publications(policy, evidence, root, prereg, frozen, rows, trace)
    trace.update(strata_sha256=strata_sha, rights_sha256=rights_sha, custodian_id=rights["custodian_id"])
    return settings["seed"], manifest, rows, strata, publications, captures_end


def prompts(seed, manifest, rows, publications, role):
    random = Random(f"{seed}:{role}")
    items, public, audio = {}, [], {}
    for uid in sorted(rows):
        source = local_path(manifest.parent, rows[uid]["audio_path"])
        require(source.suffix.lower() in {".wav", ".flac"} and source.is_file(), "Unsupported blind audio source")
        for arm in ARMS:
            item = f"{random.getrandbits(128):032x}"
            require(item not in items, "Blind identifier collision")
            media = f"audio/{item}{source.suffix.lower()}"
            source_row = publications[arm][uid]
            public.append(dict(item_id=item, audio=media, text=source_row["published_text"]))
            audio[media] = (source, rows[uid]["audio_sha256"])
            items[item] = (uid, arm)
    return random, items, public, audio


def prepare_confirmation(args):
    policy, policy_sha = read_json(args.gates)
    evidence, _ = read_json(args.evidence)
    trace = {"gates_sha256": policy_sha}
    seed, manifest, rows, _, publications, captures_end = inputs(
        policy, policy_sha, evidence, args.evidence.resolve().parent, trace)
    generated = datetime.now(timezone.utc)
    require(generated > captures_end, "Blind packet must follow both capture runs")
    packets = {name: prompts(seed, manifest, rows, publications, name) for name in REVIEWERS}
    # Verify all local source receipts before creating any reviewer material.
    for source, sha in {entry for _, _, _, audio in packets.values() for entry in audio.values()}:
        require(digest(source) == sha, "Original blind audio hash mismatch")
    args.out.mkdir()
    hashes = {}
    for name in REVIEWERS:
        random, _, public, audio = packets[name]
        target = args.out / name
        (target / "audio").mkdir(parents=True)
        for media, (source, sha) in audio.items():
            shutil.copyfile(source, target / media)
            require(digest(target / media) == sha, "Copied blind audio hash mismatch")
        order = public.copy()
        random.shuffle(order)
        dump(target / "items.json", order)
        hashes[name] = digest(target / "items.json")
        dump(target / "ratings-template.json", [dict(item_id=row["item_id"], usable=None) for row in order])
        (target / "说明.md").write_text(INSTRUCTIONS, encoding="utf-8")
    dump(args.out / "operator-key.json", dict(scope="D-core", trace=trace,
                                             created_at=generated.isoformat(), prompts_sha256=hashes))


def review(path, expected, root, unblinded, not_before, languages):
    seal, _ = read_json(receipt(root, path))
    require(seal["kind"] == "independent_human" and clean(seal.get("reviewer_id"))
            and isinstance(seal.get("languages"), list) and languages <= set(seal["languages"]),
            "Reviewer identity or attested language coverage missing")
    sealed = utc_time(seal["sealed_at"])
    require(not_before < sealed < unblinded, "Review must be sealed before unblinding and after packet delivery")
    source = receipt(root, seal["ratings"])
    return seal["reviewer_id"], source, sealed, ratings(source, expected)


def check_packet_folder(folder, expected, audio, prompt_sha):
    prompt_file = receipt(folder, {"path": "items.json", "sha256": prompt_sha})
    shown = json.loads(prompt_file.read_text(encoding="utf-8"), object_pairs_hook=duplicate_keys,
                       parse_constant=invalid_constant)
    require(indexed(shown, "item_id") == expected, "Blind prompts differ from measured final publication")
    require(local_path(folder, "说明.md").read_text(encoding="utf-8") == INSTRUCTIONS, "Blind instructions differ")
    for media, (_, sha) in audio.items():
        receipt(folder, {"path": media, "sha256": sha})


def primary_evidence(root, record, scope, captures_end, unblinded, packets, languages, not_published):
    packet_path = receipt(root, record["operator_key"])
    packet, packet_sha = read_json(packet_path)
    generated = utc_time(packet["created_at"])
    require(packet["scope"] == "D-core" and packet["trace"] == scope and captures_end < generated < unblinded,
            "Blind packet does not bind the frozen capture and review chronology")
    expected_reviewers = set(REVIEWERS)
    require(set(packet["prompts_sha256"]) == expected_reviewers and set(record["reviewers"]) == expected_reviewers,
            "Require exactly two blinded primary reviews")
    primary = []
    for name in REVIEWERS:
        _, items, public, audio = packets[name]
        folder = local_path(packet_path.parent, name)
        check_packet_folder(folder, indexed(public, "item_id"), audio, packet["prompts_sha256"][name])
        person, source, sealed, votes = review(
            record["reviewers"][name], set(items), root, unblinded, generated, languages)
        primary.append((person, source, sealed, {items[item]: vote for item, vote in votes.items()}))
    first, second = primary
    require(first[0] != second[0] and not first[1].samefile(second[1]),
            "Independent primary reviews require distinct people and files")
    rated = first[3].keys() - not_published
    missing = {item for item in rated if first[3][item] is None or second[3][item] is None}
    disagreed = {item for item in rated if item not in missing and first[3][item] != second[3][item]}
    return packet_path, packet_sha, primary, missing, disagreed


def arbitration_scope(record, packet_sha):
    return dict(operator_key_sha256=packet_sha,
                primary_seal_sha256={name: record["reviewers"][name]["sha256"] for name in REVIEWERS})


def unpublishable(publications):
    return {(uid, arm) for arm, rows in publications.items()
            for uid, row in rows.items() if row["outcome"] == "not_published"}


def arbiter_items(seed, manifest, rows, publications, disagreements):
    random, items, public, audio = prompts(seed, manifest, rows, publications, "arbiter")
    subset = {item: row for item, row in indexed(public, "item_id").items() if items[item] in disagreements}
    return random, {item: items[item] for item in subset}, subset, {
        row["audio"]: audio[row["audio"]] for row in subset.values()}


def prepare_arbitration(args):
    policy, policy_sha = read_json(args.gates)
    evidence, _ = read_json(args.evidence)
    root = args.evidence.resolve().parent
    scope = {"gates_sha256": policy_sha}
    seed, manifest, rows, _, publications, captures_end = inputs(policy, policy_sha, evidence, root, scope)
    record = evidence["blind_review"]
    require("unblinded_at" not in record, "Prepare arbitration before unblinding")
    packets = {name: prompts(seed, manifest, rows, publications, name) for name in REVIEWERS}
    languages = {tag for row in rows.values() for tag in row["language_tags"]}
    generated = datetime.now(timezone.utc)
    _, packet_sha, _, missing, disagreed = primary_evidence(
        root, record, scope, captures_end, generated, packets, languages, unpublishable(publications))
    require(disagreed and not missing, "Only completed primary review disagreements may be adjudicated")
    args.out.mkdir()
    target = args.out / "arbiter"
    (target / "audio").mkdir(parents=True)
    random, _, subset, audio = arbiter_items(seed, manifest, rows, publications, disagreed)
    shown = list(subset.values())
    random.shuffle(shown)
    for media, (source, sha) in audio.items():
        require(digest(source) == sha, "Original arbiter audio differs from frozen identity")
        shutil.copyfile(source, target / media)
        require(digest(target / media) == sha, "Copied arbiter audio differs")
    dump(target / "items.json", shown)
    dump(target / "ratings-template.json", [dict(item_id=row["item_id"], usable=None) for row in shown])
    (target / "说明.md").write_text(INSTRUCTIONS, encoding="utf-8")
    dump(args.out / "arbitration-key.json", dict(scope=arbitration_scope(record, packet_sha),
                                                created_at=generated.isoformat(), prompts_sha256=digest(target / "items.json")))


def statement_bytes(statement):
    return (json.dumps(statement, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def verify_custody(root, record, statement, trusted_signers, *, namespace="pocketvoice-g03"):
    seal = record["custody_seal"]
    data = statement_bytes(statement)
    require(receipt(root, seal["statement"]).read_bytes() == data, "Custody seal does not match the reviewed evidence")
    signature = receipt(root, seal["signature"])
    try:
        verified = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", str(trusted_signers.resolve(strict=True)),
             "-I", statement["custodian_id"], "-n", namespace, "-s", str(signature)],
            input=data, capture_output=True, timeout=15,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("Custody signature verification timed out") from error
    require(verified.returncode == 0, "Untrusted or invalid custody signature")


def decide_blind_review(gate, policy, policy_sha, evidence, root, result, *, trusted_signers=None,
                        include_custody_statement=False):
    scope = {"gates_sha256": policy_sha}
    seed, manifest, rows, strata, publications, captures_end = inputs(
        policy, policy_sha, evidence, root, scope)
    record = evidence["blind_review"]
    unblinded = utc_time(record["unblinded_at"])
    packets = {name: prompts(seed, manifest, rows, publications, name) for name in REVIEWERS}
    not_published = unpublishable(publications)
    languages = {tag for row in rows.values() for tag in row["language_tags"]}
    _, packet_sha, primary, missing, disagreed = primary_evidence(
        root, record, scope, captures_end, unblinded, packets, languages, not_published)
    first, second = primary
    adjudicated = {}
    if "arbitration" in record:
        require(disagreed and not missing, "Only completed primary review disagreements may be adjudicated")
        key_path = receipt(root, record["arbitration_key"])
        key, key_sha = read_json(key_path)
        created = utc_time(key["created_at"])
        require(key["scope"] == arbitration_scope(record, packet_sha)
                and max(first[2], second[2]) < created < unblinded,
                "Arbitration packet must bind both sealed reviews before unblinding")
        _, mapping, subset, subset_audio = arbiter_items(seed, manifest, rows, publications, disagreed)
        check_packet_folder(local_path(key_path.parent, "arbiter"), subset, subset_audio, key["prompts_sha256"])
        third = review(record["arbitration"], set(subset), root, unblinded, created, languages)
        require(third[0] not in {first[0], second[0]} and not any(third[1].samefile(row[1]) for row in primary),
                "Adjudication requires a third independent person and file")
        adjudicated = {mapping[item]: vote for item, vote in third[3].items()}
        result["trace"]["arbitration_key_sha256"] = key_sha

    cluster_ids = clusters(rows)
    grouped = {arm: {stratum: defaultdict(lambda: [0, 0, 0]) for stratum in STRATA} for arm in ARMS}
    for item in first[3]:
        uid, arm = item
        votes = grouped[arm][strata[uid]][cluster_ids[uid]]
        if item in not_published:
            usable = False
        elif item in missing:
            usable = None
        elif item in disagreed:
            usable = adjudicated.get(item)
        else:
            usable = first[3][item]
        votes[0] += usable is True
        votes[1] += usable is None
        votes[2] += 1

    confidence = policy["comparison"]["confidence_level"]
    require(type(confidence) in {int, float} and 0 < confidence < 1, "Invalid G03 confidence")
    measurements = {}
    statuses = []
    for arm, groups in grouped.items():
        measurements[arm] = {}
        for stratum, threshold in (("normal", gate["normal_core_min_fraction"]),
                                   ("difficult", gate["preregistered_difficult_min_fraction"])):
            require(type(threshold) in {int, float} and 0 < threshold < 1, "Invalid G03 threshold")
            counts = list(groups[stratum].values())
            low, high = bounded_cluster_ratio_interval(counts, tail_probability=(1 - confidence) / 4)
            usable, unresolved, total = map(sum, zip(*counts))
            largest = max(count[2] for count in counts)
            status = "pass" if low >= threshold else "fail" if high < threshold else "undetermined"
            if arm == "candidate":
                statuses.append(status)
            measurements[arm][stratum] = dict(clusters=len(counts), usable=usable, unresolved=unresolved,
                                              total=total, largest_cluster_weight=largest / total,
                                              all_usable_lower_bound=((1 - confidence) / 4) ** (largest / total),
                                              interval=[low, high], threshold=threshold)
    unresolved_reviews = len(missing) + sum(adjudicated.get(item) is None for item in disagreed)
    status = "fail" if "fail" in statuses else "pass" if set(statuses) == {"pass"} else "undetermined"
    result["trace"].update({key: value for key, value in scope.items() if key != "custodian_id"},
                           packet_sha256=packet_sha)
    binding = dict(scope, packet_sha256=packet_sha)
    if "arbitration_key_sha256" in result["trace"]:
        binding["arbitration_key_sha256"] = result["trace"]["arbitration_key_sha256"]
    statement = dict(gate="G03", scope="D-core", custodian_id=scope["custodian_id"],
                     binding=binding, primary_seals=arbitration_scope(record, packet_sha),
                     arbitration_seal_sha256=record["arbitration"]["sha256"] if "arbitration" in record else None,
                     unblinded_at=record["unblinded_at"])
    missing_evidence = []
    if unresolved_reviews:
        missing_evidence.append("resolve incomplete review")
    if status == "undetermined":
        missing_evidence.append("insufficient confidence")
    has_seal = trusted_signers is not None and "custody_seal" in record
    if not has_seal:
        missing_evidence.append("independently sealed custody evidence and operator trust anchor")
        status = "undetermined"
    else:
        verify_custody(root, record, statement, trusted_signers)
        if unresolved_reviews and status == "pass":
            status = "undetermined"
    if include_custody_statement:
        result["custody_statement"] = statement
    result.update(status=status, measurement={"method": METHOD, "confidence": confidence,
                                              "custody_seal_verified": has_seal,
                                              "scope": "Intervals simultaneous within each arm",
                                              "not_published": len(not_published),
                                              "missing_initial": len(missing), "disagreements": len(disagreed),
                                              "unresolved_reviews": unresolved_reviews, "arms": measurements},
                  missing=missing_evidence)


def prepare_custody_statement(args):
    report = decide(args.gates, args.evidence, include_custody_statement=True)
    gate, = [entry for entry in report["gates"] if entry["id"] == "G03"]
    require("custody_statement" in gate, "Complete the G03 evidence before requesting the custody seal")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(gate["custody_statement"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--arbitration", action="store_true")
    action.add_argument("--custody-statement", action="store_true")
    args = parser.parse_args()
    try:
        if args.custody_statement:
            handler = prepare_custody_statement
        elif args.arbitration:
            handler = prepare_arbitration
        else:
            handler = prepare_confirmation
        handler(args)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
