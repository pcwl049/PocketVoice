#include "local_history.h"

#include <algorithm>
#include <array>
#include <bit>
#include <charconv>
#include <fstream>
#include <string>
#include <system_error>
#include <vector>

namespace stt {
namespace fs = std::filesystem;
namespace {

constexpr auto kLifetime = std::chrono::hours(24 * 7);
constexpr uint64_t kSampleLimit = uint64_t(LocalHistory::sampleRate) * 30 * 60;
constexpr uint64_t kByteLimit = 128 * 1024 * 1024;
constexpr uint32_t kTextByteLimit = 16 * 1024;
constexpr std::string_view kExtension = ".pvh";
constexpr std::array<char, 4> kMagic{'P', 'V', 'H', '1'};
constexpr uint64_t kHeaderSize = 12;
static_assert(std::endian::native == std::endian::little && sizeof(float) == 4);

int64_t milliseconds(LocalHistory::Clock::time_point time) {
    return std::chrono::duration_cast<std::chrono::milliseconds>(time.time_since_epoch()).count();
}

struct Entry {
    fs::path path;
    int64_t timestamp;
    uint32_t samples;
    uint64_t bytes;
};

bool readEntry(const fs::directory_entry& file, Entry& entry, std::error_code& ec) {
    const auto name = file.path().stem().string();
    const auto dash = name.find('-');
    if (dash == std::string::npos || !file.is_regular_file(ec) || ec) return false;
    const auto parsed = std::from_chars(name.data(), name.data() + dash, entry.timestamp);
    if (parsed.ec != std::errc{} || parsed.ptr != name.data() + dash) return false;

    entry.bytes = file.file_size(ec);
    if (ec) return false;
    if (entry.bytes < kHeaderSize) return false;
    std::ifstream input(file.path(), std::ios::binary);
    std::array<char, 4> magic{};
    uint32_t textBytes = 0;
    input.read(magic.data(), magic.size());
    input.read(reinterpret_cast<char*>(&entry.samples), sizeof(entry.samples));
    input.read(reinterpret_cast<char*>(&textBytes), sizeof(textBytes));
    if (!input) {
        ec = std::make_error_code(std::errc::io_error);
        return false;
    }
    entry.path = file.path();
    return magic == kMagic && entry.samples > 0 && entry.samples <= kSampleLimit &&
           textBytes > 0 && textBytes <= kTextByteLimit &&
           entry.bytes == kHeaderSize + uint64_t(entry.samples) * sizeof(float) + textBytes;
}

bool eraseFile(const fs::path& path) {
    std::error_code error;
    fs::remove(path, error);
    return !error;
}

bool readEnabledMarker(const fs::path& path, std::error_code& error) {
    const auto status = fs::symlink_status(path, error);
    if (error == std::errc::no_such_file_or_directory) error.clear();
    if (error || !fs::is_regular_file(status)) return false;

    std::ifstream marker(path, std::ios::binary);
    if (!marker) {
        error = std::make_error_code(std::errc::io_error);
        return false;
    }
    const bool enabled = marker.get() == '\n' && marker.get() == std::char_traits<char>::eof() && marker.eof();
    if (marker.bad()) error = std::make_error_code(std::errc::io_error);
    return enabled && !error;
}

bool eraseEnabledMarker(const fs::path& path) {
    if (eraseFile(path)) return true;

    // If unlink is blocked but the marker is writable, invalidate future reads.
    // Still surface the failed deletion so the user can retry cleanup.
    std::error_code error;
    if (fs::is_regular_file(fs::symlink_status(path, error))) {
        std::ofstream marker(path, std::ios::binary | std::ios::trunc);
    }
    return false;
}

fs::path revocationPath(fs::path directory) {
    directory += ".revoked";
    return directory;
}

} // namespace

bool LocalHistory::open(const fs::path& directory, Clock::time_point now) {
    std::lock_guard lock(m_mutex);
    if (directory.empty()) return false;
    if (m_directory != directory) {
        if (!m_directory.empty()) return false;
        std::error_code ec;
        const auto revocation = revocationPath(directory);
        const auto revocationStatus = fs::symlink_status(revocation, ec);
        if (ec == std::errc::no_such_file_or_directory) ec.clear();
        if (ec) return false;
        const bool revoked = fs::exists(revocationStatus);
        const auto marker = directory / "enabled";
        const bool enabled = !revoked && readEnabledMarker(marker, ec);
        if (ec) return false;
        if (revoked && eraseEnabledMarker(marker)) eraseFile(revocation);
        m_directory = directory;
        m_enabled = enabled;
        ++m_generation;
    }
    const bool ready = m_enabled ? trimLocked(now, 0, 0) : purgeLocked();
    m_captureToken = ready && m_enabled ? m_generation : 0;
    return ready;
}

bool LocalHistory::setEnabled(bool enabled, Clock::time_point now) {
    std::lock_guard lock(m_mutex);
    if (m_directory.empty()) return false;
    if (!enabled) return withdrawLocked();
    if (m_enabled) {
        const bool ready = trimLocked(now, 0, 0);
        m_captureToken = ready ? m_generation : 0;
        return ready;
    }
    if (!purgeLocked()) return false;
    std::error_code ec;
    fs::create_directories(m_directory, ec);
    if (ec) return false;
    const auto temporary = m_directory / "enabled.part";
    std::ofstream marker(temporary, std::ios::binary | std::ios::trunc);
    marker.put('\n');
    marker.close();
    if (!marker) {
        eraseFile(temporary);
        return false;
    }
    fs::rename(temporary, m_directory / "enabled", ec);
    if (ec) {
        eraseFile(temporary);
        return false;
    }
    if (!eraseFile(revocationPath(m_directory))) return false;
    ++m_generation;
    m_enabled = true;
    m_captureToken = m_generation;
    return true;
}

bool LocalHistory::withdraw(const fs::path& directory) {
    std::lock_guard lock(m_mutex);
    if (directory.empty() || (!m_directory.empty() && m_directory != directory)) return false;
    m_directory = directory;
    return withdrawLocked();
}

bool LocalHistory::withdrawLocked() {
    m_captureToken = 0;
    m_enabled = false;
    ++m_generation;
    const bool revoked = eraseEnabledMarker(m_directory / "enabled");
    const auto revocation = revocationPath(m_directory);
    if (!revoked) {
        // The history directory may be read-only while its parent still permits writes.
        std::ofstream marker(revocation, std::ios::binary | std::ios::app);
    } else {
        eraseFile(revocation);
    }
    const bool purged = purgeLocked();
    return revoked && purged;
}

uint64_t LocalHistory::token() const {
    return m_captureToken;
}

bool LocalHistory::expire(Clock::time_point now) {
    std::lock_guard lock(m_mutex);
    return !m_enabled || trimLocked(now, 0, 0);
}

bool LocalHistory::store(uint64_t token, std::span<const float> samples, std::string_view text,
                         Clock::time_point now) {
    std::lock_guard lock(m_mutex);
    if (!token || token != m_captureToken || samples.empty() || samples.size() > kSampleLimit ||
        text.empty() || text.size() > kTextByteLimit) return false;

    const uint64_t bytes = kHeaderSize + samples.size_bytes() + text.size();
    if (!trimLocked(now, samples.size(), bytes)) return false;
    const auto timestamp = std::to_string(milliseconds(now));
    fs::path record;
    std::error_code ec;
    for (uint32_t serial = 0; ; ++serial) {
        record = m_directory / (timestamp + "-" + std::to_string(serial) + std::string(kExtension));
        const bool exists = fs::exists(record, ec);
        if (ec) return false;
        if (!exists) break;
    }
    const auto temporary = m_directory / "record.part";
    std::ofstream output(temporary, std::ios::binary | std::ios::trunc);
    const auto count = static_cast<uint32_t>(samples.size());
    const auto textBytes = static_cast<uint32_t>(text.size());
    output.write(kMagic.data(), kMagic.size());
    output.write(reinterpret_cast<const char*>(&count), sizeof(count));
    output.write(reinterpret_cast<const char*>(&textBytes), sizeof(textBytes));
    output.write(reinterpret_cast<const char*>(samples.data()), samples.size_bytes());
    output.write(text.data(), text.size());
    output.close();
    if (output) fs::rename(temporary, record, ec);
    if (!output || ec) {
        eraseFile(temporary);
        return false;
    }
    return true;
}

bool LocalHistory::purgeLocked() {
    std::error_code ec;
    fs::directory_iterator it(m_directory, ec), end;
    if (ec == std::errc::no_such_file_or_directory) return true;
    if (ec) return false;
    bool ok = true;
    for (; it != end; it.increment(ec)) {
        const auto extension = it->path().extension();
        if (extension == kExtension || extension == ".part") {
            ok = eraseFile(it->path()) && ok;
        }
        if (ec) return false;
    }
    return ok && !ec;
}

bool LocalHistory::trimLocked(Clock::time_point now, uint64_t newSamples, uint64_t newBytes) {
    uint64_t samples = newSamples;
    uint64_t bytes = newBytes;
    std::vector<Entry> records;
    std::error_code ec;
    fs::directory_iterator it(m_directory, ec), end;
    if (ec) return false;
    for (; it != end; it.increment(ec)) {
        const auto extension = it->path().extension();
        if (extension == ".part") {
            if (!eraseFile(it->path())) return false;
        } else if (extension == kExtension) {
            Entry entry{};
            const bool valid = readEntry(*it, entry, ec);
            if (ec) return false;
            if (!valid || entry.timestamp <= milliseconds(now - kLifetime) ||
                entry.timestamp > milliseconds(now)) {
                if (!eraseFile(it->path())) return false;
            } else {
                samples += entry.samples;
                bytes += entry.bytes;
                records.push_back(std::move(entry));
            }
        }
        if (ec) return false;
    }
    if (ec) return false;
    std::sort(records.begin(), records.end(), [](const auto& a, const auto& b) {
        if (a.timestamp != b.timestamp) return a.timestamp < b.timestamp;
        return a.path < b.path;
    });
    for (const auto& entry : records) {
        if (samples <= kSampleLimit && bytes <= kByteLimit) break;
        if (!eraseFile(entry.path)) return false;
        samples -= entry.samples;
        bytes -= entry.bytes;
    }
    return samples <= kSampleLimit && bytes <= kByteLimit;
}

}
