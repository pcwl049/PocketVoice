"""Collect Windows working-set observations for one already-running PocketVoice process."""

import argparse
import ctypes
from ctypes import wintypes
from hashlib import file_digest
import json
import os
from pathlib import Path
import time

from pv_next_eval import require, valid_hash


class MemoryCounters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (key, ctypes.c_size_t) for key in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
            "PrivateUsage",
        )
    ]


class PcMemory:
    def __init__(self, pid, executable, expected_sha256=None):
        require(os.name == "nt" and type(pid) is int and 0 < pid <= 0xFFFFFFFF,
                "Expected a Windows PocketVoice process PID")
        require("QueryPerformanceCounter" in time.get_clock_info("perf_counter").implementation,
                "Expected the Windows QPC timebase")
        require(expected_sha256 is None or valid_hash(expected_sha256), "Invalid expected PC executable digest")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        self.wait = kernel.WaitForSingleObject
        self.wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.wait.restype = wintypes.DWORD
        self.close = kernel.CloseHandle
        self.close.argtypes = [wintypes.HANDLE]
        self.close.restype = wintypes.BOOL
        open_process = kernel.OpenProcess
        open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_process.restype = wintypes.HANDLE
        self.memory = psapi.GetProcessMemoryInfo
        self.memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
        self.memory.restype = wintypes.BOOL
        # SYNCHRONIZE and PROCESS_QUERY_LIMITED_INFORMATION.
        self.handle = open_process(0x101000, False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            image_name = kernel.QueryFullProcessImageNameW
            image_name.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                   ctypes.POINTER(wintypes.DWORD)]
            image_name.restype = wintypes.BOOL
            image = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(image))
            if not image_name(self.handle, 0, image, ctypes.byref(length)):
                raise ctypes.WinError(ctypes.get_last_error())
            require(Path(image.value).resolve() == executable.resolve(), "PC process image is not the selected executable")
            process_times = kernel.GetProcessTimes
            process_times.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
            process_times.restype = wintypes.BOOL
            created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if not process_times(self.handle, *(ctypes.byref(value) for value in (created, exited, kernel_time, user_time))):
                raise ctypes.WinError(ctypes.get_last_error())
            with executable.open("rb") as stream:
                image_hash = file_digest(stream, "sha256").hexdigest()
            require(expected_sha256 is None or image_hash == expected_sha256, "PC executable digest differs from the pair")
            require(self.alive(), "PC process exited before the sampler attached")
            self.identity = dict(pid=pid, executable=str(executable.resolve()), file_sha256_at_attach=image_hash,
                                 creation_filetime=(created.dwHighDateTime << 32) | created.dwLowDateTime)
        except BaseException:
            self.close(self.handle)
            raise
        self.peak = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close(self.handle)

    def alive(self):
        status = self.wait(self.handle, 0)
        if status not in {0, 258}:
            raise ctypes.WinError(ctypes.get_last_error())
        return status == 258

    def sample(self):
        if not self.alive():
            return None
        counters = MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        before = time.perf_counter_ns()
        ok = self.memory(self.handle, ctypes.byref(counters), counters.cb)
        error = ctypes.get_last_error()
        after = time.perf_counter_ns()
        if not self.alive():
            return None
        if not ok:
            raise ctypes.WinError(error)
        peak = counters.PeakWorkingSetSize
        require(peak >= counters.WorkingSetSize > 0 and peak >= self.peak, "Invalid Windows working-set counters")
        self.peak = peak
        return dict(pc_before_ns=before, pc_after_ns=after, pc_working_set_bytes=counters.WorkingSetSize,
                    pc_peak_working_set_bytes=peak, private_commit_bytes=counters.PrivateUsage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--interval", type=float, default=5)
    args = parser.parse_args()
    require(0.1 <= args.interval <= 60, "Expected a sampling interval of 0.1 to 60 seconds")
    with PcMemory(args.pid, args.exe, args.expected_sha256) as process, args.out.open("x", encoding="utf-8") as output:
        def write(row):
            output.write(json.dumps(row) + "\n")
            output.flush()

        write(dict(type="header", clock="windows_qpc_ns", **process.identity))
        samples = 0
        while (sample := process.sample()) is not None:
            write(dict(type="sample", **sample))
            samples += 1
            time.sleep(args.interval)
        write(dict(type="process_exit", observed_ns=time.perf_counter_ns(), samples=samples))
        require(samples > 0, "PC process exited before its first memory observation")


if __name__ == "__main__":
    main()
