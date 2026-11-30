#pragma once
#include "quant_runtime_power.hpp"
#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <span>

using qwen::TensorBuffer;
constexpr size_t heads = 8;
constexpr size_t capacity = 256;
constexpr size_t headWidth = 128;

struct Encoding { float scale; int32_t offset; };

Encoding encoding(const TensorBuffer& buffer) {
    const auto& tensor = buffer.tensor;
    const auto& parameters = tensor.version == QNN_TENSOR_VERSION_1 ? tensor.v1.quantizeParams : tensor.v2.quantizeParams;
    if (buffer.data_type() != QNN_DATATYPE_UFIXED_POINT_16 ||
        parameters.quantizationEncoding != QNN_QUANTIZATION_ENCODING_SCALE_OFFSET ||
        parameters.scaleOffsetEncoding.scale <= 0) {
        throw std::runtime_error("Expected UINT16 encoding for " + buffer.name);
    }
    return {parameters.scaleOffsetEncoding.scale, parameters.scaleOffsetEncoding.offset};
}

uint16_t quantize(float value, Encoding enc) {
    const float rounded = std::nearbyint(value / enc.scale) - static_cast<float>(enc.offset);
    return static_cast<uint16_t>(std::clamp(rounded, 0.0f, 65535.0f));
}

float dequantize(uint16_t value, Encoding enc) {
    return (static_cast<int32_t>(value) + enc.offset) * enc.scale;
}

#include "neon_quant.hpp"

TensorBuffer& named(const std::vector<std::unique_ptr<TensorBuffer>>& buffers, const std::string& name) {
    for (const auto& buffer : buffers) {
        if (buffer->name == name) {
            return *buffer;
        }
    }
    throw std::runtime_error("Missing tensor " + name);
}

void readInput(const std::filesystem::path& path, TensorBuffer& tensor, float minMask) {
    std::ifstream file(path, std::ios::binary);
    std::vector<float> inputs(tensor.elements());
    if (!file.read(reinterpret_cast<char*>(inputs.data()), inputs.size() * sizeof(float))) {
        throw std::runtime_error("Cannot read " + path.string());
    }
    const auto enc = encoding(tensor);
    auto* output = static_cast<uint16_t*>(tensor.pointer());
    for (size_t i = 0; i < inputs.size(); ++i) {
        const float value = tensor.name == "attention_mask" ? std::max(minMask, inputs[i]) : inputs[i];
        output[i] = quantize(value, enc);
    }
}

void writeOutput(const std::filesystem::path& path, const TensorBuffer& tensor) {
    std::ofstream file(path, std::ios::binary);
    const auto enc = encoding(tensor);
    const auto* input = static_cast<const uint16_t*>(tensor.pointer());
    std::vector<float> output(tensor.elements());
    for (size_t i = 0; i < output.size(); ++i) {
        output[i] = dequantize(input[i], enc);
    }
    if (!file.write(reinterpret_cast<const char*>(output.data()), output.size() * sizeof(float))) {
        throw std::runtime_error("Cannot write " + path.string());
    }
}

void updateCache(TensorBuffer& history, const TensorBuffer& delta, size_t pos, size_t valid = 1) {
    const auto from = encoding(delta);
    const auto to = encoding(history);
    auto* destination = static_cast<uint16_t*>(history.pointer());
    const auto* source = static_cast<const uint16_t*>(delta.pointer());
    if (history.dims != std::vector<uint32_t>{1, heads, capacity, headWidth} ||
        delta.dims.size() != 4 || delta.dims[0] != 1 || delta.dims[1] != heads ||
        delta.dims[3] != headWidth || valid > delta.dims[2] || pos + valid > capacity) {
        throw std::runtime_error("Unexpected KV layout for " + history.name);
    }
    if (fastIo) {
        for (size_t head = 0; head < heads; ++head) {
            const auto* input = source + head * delta.dims[2] * headWidth;
            auto* output = destination + (head * capacity + pos) * headWidth;
            requantizeFast(input, output, valid * headWidth, from, to);
        }
        return;
    }
    for (size_t head = 0; head < heads; ++head) {
        for (size_t row = 0; row < valid; ++row) {
            for (size_t lane = 0; lane < headWidth; ++lane) {
                destination[((head * capacity + pos + row) * headWidth) + lane] =
                    quantize(dequantize(source[(head * delta.dims[2] + row) * headWidth + lane], from), to);
            }
        }
    }
}
