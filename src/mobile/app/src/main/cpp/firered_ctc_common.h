#pragma once

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <fstream>
#include <string>
#include <string_view>
#include <vector>

namespace stt::firered {
// sherpa token tables encode an actual space as a whitespace-only prefix + id.
inline bool loadTokens(const std::string& path, std::vector<std::string>& dest) {
    std::ifstream in(path);
    std::vector<std::string> table;
    std::string line;
    while (std::getline(in, line)) {
        const auto end = line.find_last_not_of(" \t\r");
        if (end == line.npos) continue;
        const auto sep = line.find_last_of(" \t", end);
        const auto start = sep == line.npos ? 0 : sep + 1;
        unsigned id = 0;
        const char* stop = line.data() + end + 1;
        const auto [ptr, ec] = std::from_chars(line.data() + start, stop, id);
        if (ec != std::errc{} || ptr != stop || id >= (1u << 20)) return false;
        const auto symEnd = start ? line.find_last_not_of(" \t", start - 1) : line.npos;
        if (id >= table.size()) table.resize(id + 1);
        if (!table[id].empty()) return false;
        table[id] = symEnd == line.npos ? " " : line.substr(0, symEnd + 1);
    }
    if (in.bad() || table.empty()) return false;
    dest.swap(table);
    return true;
}

inline void appendToken(std::string& text, std::string_view token) {
    if (token == "<blank>") return;
    constexpr std::string_view marker = "\xe2\x96\x81";
    for (;;) {
        const auto at = token.find(marker);
        text.append(token.substr(0, at));
        if (at == token.npos) return;
        token.remove_prefix(at + marker.size());
    }
}

// blank=0; a blank between two equal tokens permits the second occurrence.
// Both backends supply their own valid-frame count (not the padded length).
template<class Value>
void decode(size_t frames, size_t vocab, Value value,
            const std::vector<std::string>& tokens, std::string& text) {
    if (!vocab) return;
    size_t prev = 0;
    for (size_t t = 0; t < frames; ++t) {
        size_t best = 0;
        float score = value(t*vocab);
        for (size_t k = 1; k < vocab; ++k) {
            const float v = value(t*vocab+k);
            if (v > score) { score = v; best = k; }
        }
        if (best && best != prev && best < tokens.size()) appendToken(text, tokens[best]);
        prev = best;
    }
}
}  // namespace stt::firered
