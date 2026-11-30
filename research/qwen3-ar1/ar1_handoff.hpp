#pragma once

inline std::vector<uint16_t> makeHandoffTable(Encoding from, Encoding to) {
    std::vector<uint16_t> table(65536);
    for (size_t code = 0; code < table.size(); ++code) {
        table[code] = quantize(dequantize(static_cast<uint16_t>(code), from), to);
    }
    return table;
}

inline void transferHidden(const uint16_t* source, uint16_t* destination, size_t size,
                           const std::vector<uint16_t>& table) {
    for (size_t i = 0; i < size; ++i) {
        destination[i] = table[source[i]];
    }
}
