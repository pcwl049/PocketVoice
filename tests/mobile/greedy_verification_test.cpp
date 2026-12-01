#include "../../research/qwen3-ar1/greedy_verification.hpp"

#include <array>
#include <cassert>
#include <initializer_list>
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
    check({}, eos[0], {}, eos, 1, 0, 0, eos[0], true);
    check({10, eos[0]}, 10, {}, eos, 1, 1, 1, {}, false);
    check({eos[0]}, eos[0], {}, eos, 0, 0, 0, {}, false);
}

} // namespace

int main() {
    checkEos(qwenEos);
    checkEos(glmEos);
    check({11, 12}, 10, {12}, qwenEos, 2, 0, 0, 10, false);
    check({10, 11}, 10, {12}, qwenEos, 2, 1, 1, 12, false);
    check({10, 11}, 10, {11}, qwenEos, 3, 2, 2, {}, false);
    try {
        qwen::verifyGreedy(std::array{10, 11}, 10, {}, qwenEos, 2);
        assert(false && "Missing a required verifier row must fail");
    } catch (const std::invalid_argument&) {
    }
}
