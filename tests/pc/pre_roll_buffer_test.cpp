#include "audio/pre_roll_buffer.h"

#include <cassert>
#include <cstdio>
#include <vector>

int main() {
    stt::PreRollBuffer buffer(10);
    buffer.setCapacitySeconds(1.0f);

    std::vector<float> first{0, 1, 2, 3, 4, 5};
    buffer.append(first.data(), first.size());
    assert(buffer.sampleCount() == 6);
    assert(buffer.totalSamples() == 6);

    std::vector<float> second{6, 7, 8, 9, 10, 11};
    buffer.append(second.data(), second.size());
    assert(buffer.sampleCount() == 10);
    assert(buffer.totalSamples() == 12);

    auto range = buffer.getRange(3, 8);
    assert(range.size() == 5);
    assert(range[0] == 3);
    assert(range[4] == 7);

    auto clipped = buffer.getRange(0, 4);
    assert(clipped.size() == 2);
    assert(clipped[0] == 2);
    assert(clipped[1] == 3);
    assert(buffer.getRange(8, 13) == (std::vector<float>{8, 9, 10, 11}));
    buffer.clear();
    assert(buffer.totalSamples() == 0 && buffer.getRange(3, 4).empty());

    puts("pre_roll_buffer tests passed");
    return 0;
}
