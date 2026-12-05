"""Verify G11 resource observations in their original PC-side QPC brackets."""

from pv_next_android_resource_verify import verify as verify_android
from pv_next_decisions import receipt_records
from pv_next_eval import require


METHOD = "raw-process-brackets-v1"


def pc_memory(rows, context):
    require(len(rows) >= 3, "Windows memory capture did not close")
    header, *body, footer = rows
    require(header["type"] == "header" and header.get("clock") == "windows_qpc_ns"
            and header["file_sha256_at_attach"] == context["pc_sha256"]
            and header["pid"] == context["pc_pid"]
            and header["creation_filetime"] == context["pc_creation_filetime"]
            and all(type(header[key]) is int and header[key] > 0 for key in ("pid", "creation_filetime")),
            "Windows memory capture belongs to a different executable, process or clock")
    require(body and footer["type"] == "process_exit" and type(footer["samples"]) is int
            and footer["samples"] == len(body), "Windows memory capture did not close")
    previous, peak = 0, 0
    windows = []
    for row in body:
        before, after = row["pc_before_ns"], row["pc_after_ns"]
        current, high = row["pc_working_set_bytes"], row["pc_peak_working_set_bytes"]
        require(row["type"] == "sample" and all(type(v) is int for v in (before, after, current, high))
                and 0 < before <= after and previous <= before and high >= current > 0 and peak <= high,
                "Invalid Windows memory sample, bracket or high-water mark")
        windows.append((before, after))
        previous, peak = after, high
    require(type(footer["observed_ns"]) is int and footer["observed_ns"] >= previous,
            "Windows process exit precedes a memory observation")
    return windows, peak


def coverage(name, windows, opened, closed, gap, playback):
    # Using the possible latest next reading and earliest preceding reading is conservative.
    windows = sorted(windows)
    require(windows and all(opened <= low <= high <= closed for low, high in windows),
            f"{name} observations lie outside the sustained window")
    first, last = windows[0], windows[-1]
    greatest_possible_gap = max(
        [first[1] - opened, closed - last[0]]
        + [right[1] - left[0] for left, right in zip(windows, windows[1:])]
    )
    require(greatest_possible_gap <= gap, f"{name} observations leave an unmeasured interval")
    if playback is not None:
        first_input, last_input = playback
        require(first[1] <= first_input <= last_input <= last[0],
                f"{name} observations do not bracket measured playback")
    return greatest_possible_gap


def observe(root, audit, settings, context, opened, closed, workload):
    require(all(audit[key] == context[key] for key in
                ("run_id", "configuration_sha256", "pc_instance", "android_instance")),
            "Resource captures belong to another run or process")
    gap = settings["maximum_sample_gap_ns"]
    require(type(gap) is int and gap > 0, "Missing frozen resource sampling cadence")
    pc_windows, pc_peak = pc_memory(list(receipt_records(root, audit["pc_log"])), context)
    android = verify_android(list(receipt_records(root, audit["android_log"])))
    require(android["installed_apk_sha256"] == context["android_sha256"]
            and all(android[key] == context["android_" + key] for key in
                    ("boot_id", "pid", "uid", "process_start_ticks")),
            "Android resource capture belongs to a different APK, boot or process")
    playback = None
    if "playback_start_ns" in workload:
        playback = workload["playback_start_ns"], workload["playback_end_ns"]
        pc_windows.extend(workload["pc_replay_memory_qpc_ns"])
        pc_peak = max(pc_peak, workload["pc_replay_peak_working_set_bytes"])
    samples = android["samples"]
    mem_windows = [sample["memory_qpc_ns"] for sample in samples]
    fgs_windows = [android["foreground_opening_qpc_ns"],
                   *(sample["foreground_qpc_ns"] for sample in samples), android["foreground_closing_qpc_ns"]]
    gaps = {
        name: coverage(name, windows, opened, closed, gap, playback)
        for name, windows in (("Windows memory", pc_windows), ("Android memory", mem_windows),
                              ("Android foreground", fgs_windows))
    }
    summary = dict(maximum_possible_gap_ns=gaps, pc_memory_observations=len(pc_windows),
                   android_memory_observations=len(mem_windows), android_foreground_snapshots=len(fgs_windows))
    peaks = dict(pc_peak_working_set_bytes=pc_peak,
                 android_peak_rss_bytes=max(sample["android_peak_rss_bytes"] for sample in samples),
                 android_pss_bytes=max(sample["android_pss_bytes"] for sample in samples))
    trace = dict(pc_resource_capture_sha256=audit["pc_log"]["sha256"],
                 android_resource_capture_sha256=audit["android_log"]["sha256"])
    return peaks, summary, trace
