#include "../../research/qwen3-ar1/kv_writeback.hpp"

#include <cassert>
#include <cstddef>
#include <cstdint>
#include <numeric>
#include <vector>

namespace {

void checkPrefix(std::size_t heads, std::size_t slots, std::size_t width,
                 std::size_t position, std::size_t accepted) {
    constexpr std::size_t channels = 128;
    constexpr std::uint16_t untouched = 65535;
    std::vector<std::uint16_t> source(heads * width * channels);
    std::iota(source.begin(), source.end(), 0);
    std::vector<std::uint16_t> history(heads * slots * channels, untouched);
    std::size_t copiedHeads = 0;
    qwen::writeKvPrefix(source.data(), history.data(), heads, channels, width, slots, position, accepted,
        [&](const std::uint16_t* input, std::uint16_t* output, std::size_t count) {
            ++copiedHeads;
            for (std::size_t index = 0; index < count; ++index) {
                output[index] = static_cast<std::uint16_t>(input[index] + 1);
            }
        });
    assert(copiedHeads == (accepted == 0 ? 0 : heads));
    for (std::size_t head = 0; head < heads; ++head) {
        for (std::size_t row = 0; row < slots; ++row) {
            for (std::size_t channel = 0; channel < channels; ++channel) {
                const auto actual = history[(head * slots + row) * channels + channel];
                if (position <= row && row - position < accepted) {
                    const auto expected = source[(head * width + row - position) * channels + channel] + 1;
                    assert(actual == expected);
                } else {
                    assert(actual == untouched);
                }
            }
        }
    }
}

} // namespace

int main() {
    checkPrefix(4, 128, 1, 127, 1);    // GLM AR1 final slot.
    checkPrefix(4, 256, 1, 128, 1);   // GLM AR1 first slot beyond the 128-slot bundle.
    checkPrefix(4, 256, 1, 255, 1);   // GLM AR1 final slot in the larger bundle.
    checkPrefix(8, 128, 64, 61, 49);  // Qwen prefill writes only the valid rows.
    checkPrefix(8, 256, 8, 254, 2);   // Qwen partial window at capacity.
    checkPrefix(8, 256, 4, 256, 0);   // Completely rejected draft.
}
