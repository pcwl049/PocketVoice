#pragma once

#include <algorithm>
#include <cstddef>
#include <span>

namespace stt {

inline bool hasAr1RepeatedSuffix(std::span<const int> tokens) {
    if (tokens.size() < 16) return false;
    for (std::size_t period = 1; period <= 4; ++period) {
        const auto window = 8 * period;
        if (tokens.size() < window) continue;
        const auto first = tokens.end() - window;
        if (std::equal(first, tokens.end() - period, first + period)) return true;
    }
    return false;
}

}
