// Sample the same libc++ steady clock used by PV_QUEUE, bracketed by CLOCK_MONOTONIC.
#include <chrono>
#include <cinttypes>
#include <cstdio>
#include <ctime>

namespace {

int64_t readNs(clockid_t clock) {
    timespec stamp{};
    if (clock_gettime(clock, &stamp) != 0) return -1;
    return stamp.tv_sec * INT64_C(1000000000) + stamp.tv_nsec;
}

}

int main() {
    uint32_t request = 0;
    while (std::scanf("%" SCNu32, &request) == 1) {
        const auto before = readNs(CLOCK_MONOTONIC);
        const auto now = std::chrono::steady_clock::now().time_since_epoch();
        const auto steady = std::chrono::duration_cast<std::chrono::nanoseconds>(now).count();
        const auto after = readNs(CLOCK_MONOTONIC);
        const auto boot = readNs(CLOCK_BOOTTIME);
        const auto bootAfter = readNs(CLOCK_MONOTONIC);
        if (before < 0 || steady < before || steady > after || boot < after || bootAfter < after) return 1;
        if (std::printf("%" PRIu32 " %" PRId64 " %" PRId64 " %" PRId64 " %" PRId64 " %" PRId64 "\n",
                        request, before, static_cast<int64_t>(steady), after, boot, bootAfter) < 0
            || std::fflush(stdout) != 0) return 2;
    }
    return std::feof(stdin) ? 0 : 3;
}
