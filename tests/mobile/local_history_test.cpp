#include "../../src/mobile/app/src/main/cpp/local_history.h"

#include <array>
#include <cassert>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>

namespace fs = std::filesystem;
using namespace std::chrono_literals;

int main(int argc, char** argv) {
    assert(argc == 2);
    const fs::path dir = argv[1];
    const auto at = stt::LocalHistory::Clock::time_point(500h);
    const std::array<float, 4> pcm{0.1f, -0.1f, 0.02f, -0.04f};

    stt::LocalHistory history;
    assert(history.open(dir, at));
    assert(!history.token() && !fs::exists(dir));
    assert(!history.store(0, pcm, "never collect", at));
    assert(history.setEnabled(true, at));
    const auto firstToken = history.token();
    assert(firstToken && !history.store(0, pcm, "queued while disabled", at));
    assert(history.store(firstToken, pcm, "before restart", at));

    const auto count = [&]() {
        size_t total = 0;
        for (const auto& entry : fs::directory_iterator(dir)) {
            if (entry.path().extension() == ".pvh") ++total;
        }
        return total;
    };
    assert(count() == 1);
    stt::LocalHistory rebooted;
    assert(rebooted.open(dir, at + 1h));
    assert(rebooted.token() && count() == 1);
    std::ofstream(dir / "record.part") << "partial";
    assert(rebooted.expire(at + 168h));
    assert(count() == 0 && !fs::exists(dir / "record.part"));

    const uint32_t maxSamples = stt::LocalHistory::sampleRate * 30 * 60;
    const auto createRecord = [&](std::chrono::hours offset, unsigned serial,
                                  uint32_t samples, uint32_t textBytes) {
        const auto stamp = std::chrono::duration_cast<std::chrono::milliseconds>((at + offset).time_since_epoch()).count();
        const auto path = dir / (std::to_string(stamp) + "-" + std::to_string(serial) + ".pvh");
        std::ofstream stream(path, std::ios::binary);
        stream.write("PVH1", 4);
        stream.write(reinterpret_cast<const char*>(&samples), 4);
        stream.write(reinterpret_cast<const char*>(&textBytes), 4);
        stream.close();
        assert(stream.good());
        fs::resize_file(path, 12 + uint64_t(samples) * sizeof(float) + textBytes);
        return path;
    };
    const auto fullRecord = createRecord(168h, 0, maxSamples, 1);
    assert(rebooted.store(rebooted.token(), pcm, "evict old audio by duration", at + 169h));
    assert(count() == 1 && !fs::exists(fullRecord));

    const auto longRecord = createRecord(170h, 0, maxSamples - 2000, 1);
    for (unsigned serial = 0; serial < 1200; ++serial) {
        createRecord(169h, serial + 1, 1, 16384);
    }
    assert(rebooted.expire(at + 171h));
    uint64_t retainedBytes = 0;
    for (const auto& entry : fs::directory_iterator(dir)) {
        if (entry.path().extension() == ".pvh") retainedBytes += entry.file_size();
    }
    assert(fs::exists(longRecord) && count() < 1202 && retainedBytes <= 128 * 1024 * 1024);

    const auto oldToken = rebooted.token();
    assert(!rebooted.withdraw(dir / "unrelated") && rebooted.token() == oldToken);
    assert(rebooted.setEnabled(false, at + 169h));
    assert(!rebooted.token() && count() == 0 && !fs::exists(dir / "enabled"));
    assert(rebooted.setEnabled(true, at + 169h));
    assert(rebooted.token() && rebooted.token() != oldToken);
    assert(!rebooted.store(oldToken, pcm, "never collect from old generation", at + 169h));
    assert(rebooted.store(rebooted.token(), pcm, "new consent", at + 169h));
    assert(rebooted.setEnabled(false, at + 169h));
    assert(count() == 0);

    const auto marker = dir / "enabled";
    assert(fs::create_directory(marker));
    std::ofstream(marker / "unexpected") << '\n';
    const auto orphan = createRecord(170h, 0, 1, 1);
    stt::LocalHistory invalidMarker;
    assert(invalidMarker.open(dir, at + 171h));
    assert(!invalidMarker.token() && !fs::exists(orphan));
    assert(!invalidMarker.setEnabled(false, at + 171h));
    stt::LocalHistory afterFailedRemoval;
    assert(afterFailedRemoval.open(dir, at + 171h) && !afterFailedRemoval.token());
    assert(fs::remove(marker / "unexpected") && fs::remove(marker));

    std::ofstream(marker, std::ios::binary) << "\ninvalid";
    stt::LocalHistory malformedMarker;
    assert(malformedMarker.open(dir, at + 171h) && !malformedMarker.token());
    assert(malformedMarker.setEnabled(true, at + 171h) && malformedMarker.token());
    assert(malformedMarker.setEnabled(false, at + 171h));

#ifndef _WIN32
    std::ofstream(marker, std::ios::binary) << '\n';
    const auto retained = createRecord(171h, 0, 1, 1);
    fs::permissions(marker, fs::perms::none);
    stt::LocalHistory retry;
    const bool markerUnreadable = !std::ifstream(marker);
    if (markerUnreadable) {
        assert(!retry.open(dir, at + 171h) && !retry.token());
        assert(fs::exists(retained));
    }
    fs::permissions(marker, fs::perms::owner_read | fs::perms::owner_write);
    assert(retry.open(dir, at + 171h));
    assert(retry.token() && fs::exists(retained));

    fs::permissions(retained, fs::perms::none);
    if (!std::ifstream(retained)) {
        assert(!retry.expire(at + 171h));
        assert(fs::exists(retained));
    }
    fs::permissions(retained, fs::perms::owner_read | fs::perms::owner_write);
    assert(retry.expire(at + 171h) && fs::exists(retained));
    assert(retry.setEnabled(false, at + 171h));

    stt::LocalHistory deniedRemoval;
    assert(deniedRemoval.open(dir, at + 171h));
    assert(deniedRemoval.setEnabled(true, at + 171h));
    assert(deniedRemoval.store(deniedRemoval.token(), pcm, "erase after permissions recover", at + 171h));
    fs::permissions(marker, fs::perms::owner_read);
    fs::permissions(dir, fs::perms::owner_read | fs::perms::owner_exec);
    const bool directoryReadOnly = !std::ofstream(dir / "check.part");
    if (directoryReadOnly) {
        assert(!std::ofstream(marker, std::ios::app));
        assert(!deniedRemoval.setEnabled(false, at + 171h) && !deniedRemoval.token());
        assert(std::ifstream(marker, std::ios::binary).get() == '\n' && count() == 1);
    }
    fs::permissions(dir, fs::perms::owner_all);
    fs::permissions(marker, fs::perms::owner_read | fs::perms::owner_write);
    if (!directoryReadOnly) assert(deniedRemoval.setEnabled(false, at + 171h));
    stt::LocalHistory afterDeniedRemoval;
    assert(afterDeniedRemoval.open(dir, at + 171h));
    assert(!afterDeniedRemoval.token() && count() == 0 && !fs::exists(marker));
    assert(afterDeniedRemoval.setEnabled(true, at + 171h) && afterDeniedRemoval.token());
    assert(afterDeniedRemoval.setEnabled(false, at + 171h));

    std::ofstream(marker, std::ios::binary) << '\n';
    const auto pendingWithdrawal = createRecord(171h, 0, 1, 1);
    fs::permissions(marker, fs::perms::none);
    stt::LocalHistory withdrawBeforeOpen;
    if (!std::ifstream(marker)) {
        assert(!withdrawBeforeOpen.open(dir, at + 171h));
        assert(fs::exists(pendingWithdrawal));
    }
    assert(withdrawBeforeOpen.withdraw(dir));
    assert(!withdrawBeforeOpen.token() && !fs::exists(marker) && !fs::exists(pendingWithdrawal));
    stt::LocalHistory afterWithdrawal;
    assert(afterWithdrawal.open(dir, at + 171h) && !afterWithdrawal.token());
#endif
    std::cout << "LocalHistory regression passed\n";
}
