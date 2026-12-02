#include "../../research/qwen3-ar1/quant_io_fast.hpp"

#include <cfenv>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <numeric>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

void checkCodes(const std::string& label, Encoding from, Encoding to) {
    constexpr std::size_t codeCount = std::size_t{1} << 16;
    std::vector<uint16_t> source(codeCount);
    std::iota(source.begin(), source.end(), 0);
    std::vector<uint16_t> target(codeCount + 2, 42);
    requantizeFast(source.data(), target.data() + 1, source.size(), from, to);

    for (std::size_t i = 0; i < codeCount; ++i) {
        const auto expected = quantize(dequantize(source[i], from), to);
        if (target[i+1] != expected) {
            throw std::runtime_error(label + " differs at code " + std::to_string(i));
        }
    }
    if (target.front() != 42 || target.back() != 42) {
        throw std::runtime_error(label + " touched data outside the destination");
    }
    for (const std::size_t tail : {1, 2, 3}) {
        requantizeFast(source.data() + 1, target.data() + 1, codeCount - tail, from, to);
        for (std::size_t i = 0; i < codeCount - tail; ++i) {
            if (target[i+1] != quantize(dequantize(source[i+1], from), to)) {
                throw std::runtime_error(label + " differs on a mixed vector and scalar pass");
            }
        }
    }
}

void checkWriteback(const std::string& label, Encoding from, Encoding to, std::size_t rows) {
    constexpr std::size_t heads = 4, width = 128, slots = 128;
    std::vector<uint16_t> source(heads * rows * width);
    std::iota(source.begin(), source.end(), 32768);
    for (const std::size_t accepted : {std::size_t{0}, std::size_t{1}, rows}) {
        std::vector<uint16_t> history(heads * slots * width, 42);
        const auto position = slots - accepted;
        qwen::writeKvPrefix(source.data(), history.data(), heads, width, rows, slots, position, accepted,
            [=](const uint16_t* src, uint16_t* dst, std::size_t count) {
                requantizeFast(src, dst, count, from, to);
            });
        for (std::size_t head = 0; head < heads; ++head) {
            for (std::size_t lane = 0; lane < slots * width; ++lane) {
                auto expected = uint16_t{42};
                if (lane >= position * width) {
                    expected = quantize(dequantize(source[head * rows * width + lane - position * width], from), to);
                }
                if (history[head * slots * width + lane] != expected) {
                    throw std::runtime_error(label + " published the wrong KV row or changed an uncommitted slot");
                }
            }
        }
    }
}

} // namespace

int main(int argc, char** argv) {
    if (argc != 3 || std::fesetround(FE_TONEAREST)) return 2;
    std::size_t expected = 0;
    const std::string_view countText(argv[2]);
    const auto [end, error] = std::from_chars(countText.data(), countText.data() + countText.size(), expected);
    if (error != std::errc{} || end != countText.data() + countText.size() || !expected) return 2;
    std::ifstream input(argv[1]);
    if (!input) return 2;
    std::string line;
    std::size_t count = 0;
    while (std::getline(input, line)) {
        std::istringstream fields(line);
        std::string label, extra;
        Encoding from{}, to{};
        if (!(fields >> label >> from.scale >> from.offset >> to.scale >> to.offset) || fields >> extra) return 2;
        if (!(std::isfinite(from.scale) && std::isfinite(to.scale) && from.scale > 0 && to.scale > 0
                && from.offset >= -65535 && from.offset <= 0 && to.offset >= -65535 && to.offset <= 0)) {
            throw std::runtime_error("Invalid GLM encoding: " + label);
        }
        checkCodes(label, from, to);
        for (const std::size_t rows : {1, 2, 4, 8}) checkWriteback(label, from, to, rows);
        ++count;
    }
    if (!input.eof() || count != expected) return 2;
    std::cout << count << " GLM KV pairs agree with scalar requantization for all 65536 codes\n";
}
