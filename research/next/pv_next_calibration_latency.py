"""Check the G08 stable-text P95 route on the same measured D-adapt arms."""
from hashlib import sha256

from pv_next_calibration_accuracy import mer_totals, prediction_snapshots
from pv_next_decisions import classify, receipt_snapshot
from pv_next_eval import clean, parse_jsonl, require, utc_time, valid_hash
from pv_next_response import (METHOD, after, capture_clock, interval, paired_quantiles, speech_time,
                              time_at, timestamp, upper_status)
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap


ARMS = ("baseline", "candidate")
INPUT_KIND = "matched_pcm_replay"
BOUNDARIES = ("premature_endpoint", "tail_omission")
TIMING_SOURCES = {"capture": "observed_pcm_delivery", "raw_terminal": "observed_final_request_terminal",
                  "stable_commit": "observed_final_commit_and_formatting"}


def indexed_snapshot(snapshot, expected):
    path, raw = snapshot
    indexed = {}
    for row in parse_jsonl((line.decode("utf-8") for line in raw.splitlines()), path.name):
        uid = row["utterance_id"]
        require(uid in expected and uid not in indexed, "Invalid or repeated G08 timing case")
        indexed[uid] = row
    require(indexed.keys() == expected, "G08 timing records omitted a frozen case")
    return indexed


def latency_spec(policy, g08, settings, record, root, cohort, targets, inputs):
    latency = settings["latency"]
    require(cohort["speakers"] >= 30, "D-adapt confirmation requires at least 30 speakers")
    require(latency["method"] == METHOD and type(latency["min_clusters"]) is int and latency["min_clusters"] >= 2
            and type(latency["resamples"]) is int and 100 <= latency["resamples"] <= 20_000
            and type(latency["seed"]) is int, "Invalid frozen G08 latency statistics")
    drift, uncertainty = latency["max_clock_drift_ppm"], latency["max_anchor_width_ns"]
    wall_alignment = latency["max_wall_clock_alignment_ns"]
    require(type(drift) is int and 0 <= drift < 1_000_000 and type(uncertainty) is int and uncertainty >= 0
            and type(wall_alignment) is int and wall_alignment >= 0,
            "Invalid frozen replay clock limits")
    ids = latency["utterance_ids"]
    require(isinstance(ids, list) and ids and all(isinstance(uid, str) and uid in targets for uid in ids)
            and len(set(ids)) == len(ids), "G08 timing must use a distinct frozen D-adapt slice")
    minimum_speakers = latency["min_timing_speakers"]
    require(type(minimum_speakers) is int and minimum_speakers >= 2, "Invalid frozen timing speaker minimum")
    cases = indexed_snapshot(receipt_snapshot(root, latency["speech_boundaries"]), set(ids))
    for uid, row in cases.items():
        early, late = interval(row["last_speech_frames"])
        require(row["audio_sha256"] == targets[uid]["audio_sha256"] and 0 < early <= late <= inputs[uid]["pcm"]["frames"]
                and clean(row["annotator_id"]), "Frozen speech boundary is outside the verified PCM")
    timings = {arm: indexed_snapshot(receipt_snapshot(root, record["timing"][arm]), set(ids)) for arm in ARMS}
    sources = {arm: {kind: indexed_snapshot(receipt_snapshot(root, record["sources"][arm][kind]), set(ids))
                     for kind in TIMING_SOURCES} for arm in ARMS}
    g02, = [gate for gate in policy["gates"] if gate["id"] == "G02"]
    improvement = g08["routes"]["latency"]["min_relative_improvement_fraction"]
    confidence = policy["comparison"]["confidence_level"]
    require(type(improvement) in {int, float} and 0 < improvement < 1 and confidence == 0.95
            and g02["metric"] == "candidate minus B0 MER" and g02["decision_statistic"] == "upper confidence bound",
            "Unsupported G08 delay or G02 quality statistic")
    require(g08["routes"]["latency"]["required"] == ["G02", "G04"]
            and type(g02["max_delta_percentage_points"]) in {int, float}
            and 0 <= g02["max_delta_percentage_points"] < float("inf"), "Invalid frozen G08 quality dependencies")
    max_increase = dict(premature_endpoint=g08["routes"]["latency"]["max_increase_premature_endpoints"],
                        tail_omission=g08["routes"]["latency"]["max_increase_tail_omissions"])
    require(all(type(value) is int and value == 0 for value in max_increase.values()),
            "G08 latency cannot allow an increase in premature endpoints or tail omissions")
    return dict(settings=latency, cases=cases, timings=timings, sources=sources,
                predictions=prediction_snapshots(root, record["predictions"]),
                improvement=improvement, confidence=confidence, max_quality_delta=g02["max_delta_percentage_points"],
                max_increase=max_increase)


def bind_wall_and_replay_time(capture, anchors, qpc_ns, utc_at, limit):
    offset = utc_time(utc_at) - utc_time(capture["opened_at"])
    delta_ns = (offset.days * 86400 + offset.seconds) * 1_000_000_000 + offset.microseconds * 1000
    _, low, high = anchors[0]
    require(low + delta_ns - limit <= qpc_ns <= high + delta_ns + limit,
            "Observed UTC and replay QPC timestamps do not align")


def timing_delays(spec, evidence, observed, publications):
    delays, flags = {}, {}
    for arm in ARMS:
        run = evidence[arm]
        operator = run["operator_id"]
        require(clean(operator), "Calibration timing needs a recorded run operator")
        delays[arm], flags[arm] = {}, {key: set() for key in BOUNDARIES}
        requests = set()
        for uid, item in spec["timings"][arm].items():
            case, sample = spec["cases"][uid], observed[arm][uid]
            capture, verdict, commit, terminal = (item[key] for key in ("capture", "boundary_review", "stable_commit", "raw_terminal"))
            request = item["connection_epoch"], item["request_id"]
            require(all(clean(part) for part in request) and request not in requests, "Missing or repeated replay request identity")
            requests.add(request)
            for kind, source_kind in TIMING_SOURCES.items():
                source = spec["sources"][arm][kind][uid]
                require(source["source"] == source_kind and source["event"] == item[kind]
                        and all(source[key] == item[key] for key in ("run_id", "configuration_sha256", "audio_sha256",
                                                                    "connection_epoch", "request_id")),
                        "Timing summary differs from the independently captured replay event")
            pcm = sample["pre_adaptation_pcm"]
            require(item["run_id"] == sample["run_id"] and item["configuration_sha256"] == run["configuration_sha256"]
                    and item["audio_sha256"] == sample["audio_sha256"] and capture["run_id"] == sample["run_id"]
                    and capture["recorded_pcm_sha256"] == pcm["sha256"]
                    and capture["sample_rate"] == pcm["rate"] and capture["last_speech_frames"] == case["last_speech_frames"]
                    and clean(capture["pc_clock_id"]) and case["annotator_id"] != operator,
                    "Calibration timing input or clock differs from the sealed paired observation")
            publication = publications[arm][uid]
            rendered_text = (sha256(publication["published_text"].encode("utf-8")).hexdigest()
                             if publication["outcome"] == "published" else None)
            require(verdict["source"] == "independent_boundary_review" and clean(verdict["observer_id"])
                    and verdict["observer_id"] != operator and verdict["run_id"] == sample["run_id"]
                    and verdict["raw_text_sha256"] == sample["raw_text_sha256"]
                    and verdict["publication_id"] == publication.get("publication_id")
                    and verdict["rendered_text_sha256"] == rendered_text
                    and all(type(verdict[key]) is bool for key in BOUNDARIES),
                    "Missing independent early endpoint or tail omission judgment")
            for key in BOUNDARIES:
                if verdict[key]:
                    flags[arm][key].add(uid)
            anchors = capture_clock(capture, spec["settings"]["max_clock_drift_ppm"],
                                    spec["settings"]["max_anchor_width_ns"], input_kind=INPUT_KIND)
            require(anchors[0][0] == 0 and anchors[-1][0] == pcm["frames"], "Replay clock does not cover the full observed PCM")
            require(utc_time(capture["opened_at"]) == utc_time(sample["input_at"]),
                    "Replay clock origin differs from the observed input time")
            require(terminal["pc_clock_id"] == capture["pc_clock_id"] and terminal["terminal"] == sample["terminal"]
                    and terminal["raw_text_sha256"] == sample["raw_text_sha256"]
                    and utc_time(terminal["observed_at"]) == utc_time(sample["terminal_at"]),
                    "Raw replay terminal does not match the measured request")
            limit = spec["settings"]["max_wall_clock_alignment_ns"]
            terminal_ns = timestamp(terminal["qpc_ns"])
            bind_wall_and_replay_time(capture, anchors, terminal_ns, terminal["observed_at"], limit)
            if sample["terminal"] != "text":
                require(commit is None, "A request without text cannot supply a stable-text timestamp")
                continue
            speech_end = speech_time(anchors, case["last_speech_frames"])
            require(commit is not None and publication["outcome"] == "published"
                    and commit["source"] == "observed_final_stable_text" and commit["pc_clock_id"] == capture["pc_clock_id"]
                    and commit["run_id"] == sample["run_id"]
                    and commit["terminal_text_sha256"] == sample["raw_text_sha256"]
                    and valid_hash(commit["stable_text_sha256"]) and commit["formatted_text_sha256"] == rendered_text
                    and commit["formatted_from_sha256"] == commit["stable_text_sha256"]
                    and commit["formatter_configuration_sha256"] == run["configuration_sha256"]
                    and utc_time(sample["terminal_at"]) <= utc_time(commit["observed_at"]) <= utc_time(publication["observed_at"])
                    and commit["publication_id"] == publication["publication_id"],
                    "Stable text does not bind the measured terminal and observed publication")
            commit_ns = timestamp(commit["ns"])
            delays[arm][uid] = after(speech_end, commit_ns)
            bind_wall_and_replay_time(capture, anchors, commit_ns, commit["observed_at"], limit)
            covered = timestamp(terminal["covered_through_frame"])
            require(case["last_speech_frames"][1] <= covered <= pcm["frames"]
                    and time_at(anchors, covered)[1] <= terminal_ns <= commit_ns,
                    "Final recognition did not process the speech endpoint before stable commit")
    return delays, flags


def score_latency(spec, root, evidence, targets, metadata, observed, publications, critical):
    settings = spec["settings"]
    stats = dict(resamples=settings["resamples"], seed=settings["seed"], confidence=spec["confidence"])
    totals = mer_totals(root, settings["reference_root"], sorted(targets), spec["predictions"], targets, metadata, observed)
    quality = paired_cluster_bootstrap([ClusterTotals(group, base, units, candidate, units)
                                        for group, (base, candidate, units) in totals.items()],
                                       min_clusters=settings["min_clusters"], **stats)
    quality_status = classify(quality.ci_low_pp, quality.ci_high_pp, spec["max_quality_delta"])
    delays, boundary_flags = timing_delays(spec, evidence, observed, publications)
    missing_latency = {arm: len(spec["cases"]) - len(delays[arm]) for arm in ARMS}
    new_boundary_errors = {key: len(boundary_flags["candidate"][key] - boundary_flags["baseline"][key])
                           for key in BOUNDARIES}
    boundary_pass = all(new_boundary_errors[key] <= spec["max_increase"][key] for key in BOUNDARIES)
    new_missing_text = sum(observed["baseline"][uid]["terminal"] == "text"
                           and observed["candidate"][uid]["terminal"] != "text" for uid in targets)
    new_missing_publication = sum(publications["baseline"][uid]["outcome"] == "published"
                                  and publications["candidate"][uid]["outcome"] != "published" for uid in targets)
    require(all(observed[arm][uid]["terminal"] == "text" or publications[arm][uid]["outcome"] == "not_published"
                for arm in ARMS for uid in targets), "A failed or empty recognition cannot bind a positive publication")
    timing = None
    timing_speakers = len({metadata[uid]["speaker"] for uid in spec["cases"]})
    timing_status = "fail" if any(missing_latency.values()) else "undetermined"
    if not any(missing_latency.values()):
        grouped = {}
        for uid in sorted(spec["cases"]):
            group = grouped.setdefault(metadata[uid]["group"], ([], []))
            for index, arm in enumerate(ARMS):
                group[index].append(delays[arm][uid])
        if len(grouped) >= settings["min_clusters"] and timing_speakers >= settings["min_timing_speakers"]:
            timing = paired_quantiles(grouped, fraction=0.95, **stats)
            timing_status = upper_status(timing["relative_degradation_interval"], -spec["improvement"])
    critical_status = (critical["status"] if critical["measurement"]["custody_seal_verified"] is True
                       else "undetermined")
    statuses = (timing_status, quality_status, critical_status,
                "pass" if boundary_pass and not new_missing_text and not new_missing_publication else "fail")
    state = "fail" if "fail" in statuses else "pass" if set(statuses) == {"pass"} else "undetermined"
    return state, dict(timing=timing, timing_status=timing_status, timing_speakers=timing_speakers,
                       missing_stable_text=missing_latency,
                       improvement_fraction=spec["improvement"], critical_status=critical_status,
                       critical_missing=critical["missing"], quality_status=quality_status,
                       quality_delta_interval_pp=[quality.ci_low_pp, quality.ci_high_pp],
                       boundary_counts={arm: {key: len(flags) for key, flags in by_kind.items()}
                                        for arm, by_kind in boundary_flags.items()}, new_boundary_errors=new_boundary_errors,
                       new_missing_text=new_missing_text, new_missing_publication=new_missing_publication,
                       boundary_pass=boundary_pass)
