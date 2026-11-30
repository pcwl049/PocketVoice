#pragma once
#include <arm_neon.h>

inline const bool fastIo = [] {
    const char* mode = std::getenv("PV_QWEN_FAST_IO");
    return mode && std::string_view(mode) == "1";
}();

inline uint16x4_t scaleToU16(float32x4_t values, Encoding enc) {
    const auto scaled = vdivq_f32(values, vdupq_n_f32(enc.scale));
    const auto rounded = vsubq_f32(vrndnq_f32(scaled), vdupq_n_f32(static_cast<float>(enc.offset)));
    const auto clipped = vminq_f32(vmaxq_f32(rounded, vdupq_n_f32(0)), vdupq_n_f32(65535));
    return vmovn_u32(vcvtq_u32_f32(clipped));
}

inline float32x4_t scaleFromU16(uint16x4_t values, Encoding enc) {
    const auto signedValues = vreinterpretq_s32_u32(vmovl_u16(values));
    const auto centered = vaddq_s32(signedValues, vdupq_n_s32(enc.offset));
    return vmulq_n_f32(vcvtq_f32_s32(centered), enc.scale);
}

inline void encodeFast(std::span<const float> values, uint16_t* output, Encoding enc) {
    size_t i = 0;
    for (; i + 4 <= values.size(); i += 4) {
        vst1_u16(output + i, scaleToU16(vld1q_f32(values.data() + i), enc));
    }
    for (; i < values.size(); ++i) output[i] = quantize(values[i], enc);
}

inline void decodeFast(const uint16_t* input, std::span<float> values, Encoding enc) {
    size_t i = 0;
    for (; i + 4 <= values.size(); i += 4) {
        vst1q_f32(values.data() + i, scaleFromU16(vld1_u16(input + i), enc));
    }
    for (; i < values.size(); ++i) values[i] = dequantize(input[i], enc);
}

inline void requantizeFast(const uint16_t* source, uint16_t* destination, size_t count,
                           Encoding from, Encoding to) {
    if (from.scale == to.scale && from.offset == to.offset) {
        std::copy_n(source, count, destination);
        return;
    }
    size_t i = 0;
    for (; i + 4 <= count; i += 4) {
        const auto values = scaleFromU16(vld1_u16(source + i), from);
        vst1_u16(destination + i, scaleToU16(values, to));
    }
    for (; i < count; ++i) destination[i] = quantize(dequantize(source[i], from), to);
}
