#pragma once

#include <cstddef>
#include <cstdint>

namespace qwen {

// Layout is [batch=1, head, row, channel]. The caller validates both tensors.
template <typename CopyHead>
inline void writeKvPrefix(const std::uint16_t* source, std::uint16_t* destination,
                          std::size_t heads, std::size_t headWidth, std::size_t sourceRows,
                          std::size_t historySlots, std::size_t position, std::size_t acceptedRows,
                          CopyHead copyHead) {
    if (acceptedRows == 0) return;
    for (std::size_t head = 0; head < heads; ++head) {
        const auto* input = source + head * sourceRows * headWidth;
        auto* output = destination + (head * historySlots + position) * headWidth;
        copyHead(input, output, acceptedRows * headWidth);
    }
}

} // namespace qwen
