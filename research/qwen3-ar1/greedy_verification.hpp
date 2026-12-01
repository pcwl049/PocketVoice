#pragma once

#include <algorithm>
#include <array>
#include <charconv>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <stdexcept>
#include <string_view>

namespace qwen {

struct FixedPrefix {
    std::array<int32_t,8> tokens{};
    size_t size = 0;
};

inline FixedPrefix parseFixedPrefix(const char* text, size_t vocabularySize, std::span<const int32_t> eos) {
    FixedPrefix prefix;
    if (!text) return prefix;
    std::string_view remaining(text);
    while (!remaining.empty() && prefix.size < prefix.tokens.size()) {
        const auto comma = remaining.find(',');
        const auto field = remaining.substr(0,comma);
        if (field.empty() || field.front() < '0' || field.front() > '9') return {};
        int32_t token = 0;
        const auto [end,error] = std::from_chars(field.data(),field.data()+field.size(),token);
        if (error != std::errc{} || end != field.data()+field.size() ||
            static_cast<size_t>(token) >= vocabularySize || std::find(eos.begin(),eos.end(),token) != eos.end()) {
            return {};
        }
        prefix.tokens[prefix.size++] = token;
        if (comma == std::string_view::npos) return prefix;
        remaining.remove_prefix(comma+1);
    }
    return {};
}

struct GreedyVerification {
    // Only non-EOS candidates in this prefix have KV rows safe to publish.
    size_t matched = 0;
    size_t publishRows = 0;
    std::optional<int32_t> next;
    bool eos = false;
};

inline GreedyVerification verifyGreedy(std::span<const int32_t> draft, int32_t nextToken,
                                       std::span<const int32_t> afterInput,
                                       std::span<const int32_t> eos, size_t remaining) {
    GreedyVerification result;
    const auto isEos = [&](int32_t token) {
        return std::find(eos.begin(),eos.end(),token) != eos.end();
    };
    if (!remaining) return result;
    const size_t count = std::min(draft.size(),remaining);
    for (size_t i = 0; i < count; ++i) {
        if (i > afterInput.size()) throw std::invalid_argument("Missing verifier row");
        const int32_t expected = i ? afterInput[i-1] : nextToken;
        if (draft[i] != expected) {
            result.next = expected;
            result.eos = isEos(expected);
            return result;
        }
        ++result.matched;
        if (isEos(expected)) {
            result.eos = true;
            return result;
        }
        ++result.publishRows;
    }
    if (count < remaining) {
        if (!count) result.next = nextToken;
        else if (afterInput.size() >= count) result.next = afterInput[count-1];
        result.eos = result.next && isEos(*result.next);
    }
    return result;
}

}  // namespace qwen
