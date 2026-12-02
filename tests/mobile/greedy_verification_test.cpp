#include "../../research/qwen3-ar1/greedy_verification.hpp"

#include <algorithm>
#include <array>
#include <cassert>
#include <initializer_list>
#include <optional>
#include <span>
#include <stdexcept>

namespace {

constexpr std::array qwenEos{151643, 151645};
constexpr std::array glmEos{59246, 59253, 59255};

void check(std::initializer_list<int32_t> draft, int32_t first,
           std::initializer_list<int32_t> after, std::span<const int32_t> eos, std::size_t budget,
           std::size_t matched, std::size_t publishRows, std::optional<int32_t> next, bool stopped) {
    const auto result = qwen::verifyGreedy({draft.begin(), draft.size()}, first,
        {after.begin(), after.size()}, eos, budget);
    assert(result.matched == matched);
    assert(result.publishRows == publishRows);
    assert(result.next == next);
    assert(result.eos == stopped);
}

void checkEos(std::span<const int32_t> eos) {
    // EOS matched in the draft, EOS returned as a correction, and new EOS
    // returned after the entire matching prefix are distinct cases.
    check({10, eos[0], 11}, 10, {eos[0], 11}, eos, 4, 2, 1, {}, true);
    check({10, 11}, 10, {eos[0]}, eos, 4, 1, 1, eos[0], true);
    check({10, 11}, 10, {11, eos[0]}, eos, 4, 2, 2, eos[0], true);
    check({eos[1]}, eos[0], {}, eos, 1, 0, 0, eos[0], true);
    check({eos[1], 10}, 10, {}, eos, 3, 0, 0, 10, false);
    check({}, eos[0], {}, eos, 1, 0, 0, eos[0], true);
    check({10, eos[0]}, 10, {}, eos, 1, 1, 1, {}, false);
    check({eos[0]}, eos[0], {}, eos, 0, 0, 0, {}, false);
}

void checkWidthMatrix(std::span<const int32_t> eos) {
    constexpr std::array<std::size_t, 3> widths{2, 4, 8};
    for (const auto stopToken : eos) {
        for (const auto width : widths) {
            for (std::size_t stopAt = 0; stopAt <= width + 1; ++stopAt) {
                std::array<int32_t, 9> target{};
                for (std::size_t i = 0; i <= width; ++i) {
                    target[i] = i == stopAt ? stopToken : 10 + static_cast<int32_t>(i);
                }
                for (std::size_t changed = 0; changed < (std::size_t{1} << width); ++changed) {
                    std::array<int32_t, 8> draft{};
                    for (std::size_t i = 0; i < width; ++i) {
                        draft[i] = (changed & (std::size_t{1} << i)) ? 100 : target[i];
                    }
                    for (std::size_t budget = 0; budget <= width + 1; ++budget) {
                        // The sequential reference can observe no more than one EOS
                        // and never compares a candidate beyond the token budget.
                        const auto comparable = std::min({budget, width, stopAt + 1});
                        const auto equal = std::mismatch(draft.begin(), draft.begin() + comparable, target.begin());
                        const auto matched = static_cast<std::size_t>(equal.first - draft.begin());
                        const bool matchedEos = matched > stopAt;
                        const bool needsNative = !matchedEos && matched < budget;
                        const auto next = needsNative ? std::optional{target[matched]} : std::nullopt;
                        const auto result = qwen::verifyGreedy({draft.data(), width}, target.front(),
                            {target.data() + 1, width}, eos, budget);
                        assert(result.matched == matched);
                        assert(result.publishRows == matched - static_cast<std::size_t>(matchedEos));
                        assert(result.next == next);
                        assert(result.eos == (matchedEos || next == stopToken));
                    }
                }
            }
        }
    }
}

void checkTruncatedVerifierRows() {
    constexpr std::array<int32_t, 8> draft{10, 11, 12, 13, 14, 15, 16, 17};
    for (const std::size_t width : {2, 4, 8}) {
        for (std::size_t rows = 0; rows + 1 < width; ++rows) {
            const std::span<const int32_t> candidates{draft.data(), width};
            const std::span<const int32_t> computed{draft.data() + 1, rows};
            try {
                qwen::verifyGreedy(candidates, draft.front(), computed, qwenEos, width);
                assert(false && "Missing a required verifier row must fail");
            } catch (const std::invalid_argument&) {
            }
            const auto limited = qwen::verifyGreedy(candidates, draft.front(), computed, qwenEos, rows + 1);
            assert(limited.matched == rows + 1);
            assert(limited.publishRows == rows + 1);
            assert(!limited.eos && !limited.next);
        }
    }
}

} // namespace

int main() {
    checkEos(qwenEos);
    checkEos(glmEos);
    checkWidthMatrix(qwenEos);
    checkWidthMatrix(glmEos);
    checkTruncatedVerifierRows();
    check({11, 12}, 10, {12}, qwenEos, 2, 0, 0, 10, false);
    check({10, 11}, 10, {12}, qwenEos, 2, 1, 1, 12, false);
    check({10, 11}, 10, {11}, qwenEos, 3, 2, 2, {}, false);
    check({11, 12, 13}, 10, {}, qwenEos, 4, 0, 0, 10, false);
    check({151645, 11, 12}, 151645, {}, qwenEos, 4, 1, 0, {}, true);
}
