#include "sample_converter.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <iterator>
#include <numbers>
#include <string_view>
#include <vector>

namespace {

class LowPass {
public:
    explicit LowPass(int rate) {
        double gain = 0;
        for (std::size_t i = 0; i < coefficients.size(); ++i) {
            const int offset = static_cast<int>(i) - 31;
            const double omega = 2 * std::numbers::pi * 7000 / rate;
            const double sinc = offset ? std::sin(omega * offset) / (std::numbers::pi * offset) : 14000.0 / rate;
            coefficients[i] = sinc * (0.54 - 0.46 * std::cos(2 * std::numbers::pi * i / 62));
            gain += coefficients[i];
        }
        for (auto& coefficient : coefficients) coefficient /= gain;
    }

    float filter(float input) {
        history[head] = input;
        double sum = 0;
        std::size_t i = head;
        for (const auto coefficient : coefficients) {
            sum += coefficient * history[i];
            i = i ? i - 1 : history.size() - 1;
        }
        head = (head + 1) % history.size();
        return static_cast<float>(sum);
    }

private:
    std::array<double, 63> coefficients{};
    std::array<float, 63> history{};
    std::size_t head = 0;
};

}  // namespace

int main(int argc, char** argv) {
    if (argc != 4) return 2;
    const std::string_view rateName = argv[1], mode = argv[2], cadence = argv[3];
    if ((rateName != "44100" && rateName != "48000") || (mode != "linear" && mode != "fir") ||
        (cadence != "whole" && cadence != "mixed")) return 2;
    const int rate = rateName == "44100" ? 44100 : 48000;
    const std::vector<char> bytes{std::istreambuf_iterator<char>(std::cin), {}};
    if (bytes.empty() || bytes.size() % sizeof(float)) return 2;
    std::vector<float> input(bytes.size() / sizeof(float));
    std::memcpy(input.data(), bytes.data(), bytes.size());
    if (!std::ranges::all_of(input, [](float sample) { return std::isfinite(sample) && std::abs(sample) <= 1; })) return 2;

    constexpr std::array<std::size_t, 9> packets{1, 2, 3, 7, 127, 4, 480, 441, 4096};
    stt::AudioStreamConverter converter({rate, 1, stt::AudioSampleType::Float32, 32});
    LowPass lowPass(rate);
    std::vector<float> output;
    const auto before = std::chrono::steady_clock::now();
    for (std::size_t i = 0, frame = 0; frame < input.size(); ++i) {
        const auto count = cadence == "whole" ? input.size() : std::min(packets[i % packets.size()], input.size() - frame);
        if (mode == "fir") {
            for (std::size_t j = frame; j < frame + count; ++j) input[j] = lowPass.filter(input[j]);
        }
        const auto samples = converter.append(reinterpret_cast<const uint8_t*>(input.data() + frame), count * sizeof(float));
        output.insert(output.end(), samples.begin(), samples.end());
        frame += count;
    }
    const auto elapsed = std::chrono::steady_clock::now() - before;
    if (output.size() != input.size() * 16000 / rate) return 3;
    std::cerr << std::chrono::duration_cast<std::chrono::nanoseconds>(elapsed).count() << '\n';
    std::cout.write(reinterpret_cast<const char*>(output.data()), output.size() * sizeof(float));
}
