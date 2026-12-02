#include "quant_io_256.hpp"
#include "ar1_handoff.hpp"

#include <QnnOpDef.h>

#include <cstdlib>
#include <iostream>
#include <string_view>

namespace {

constexpr size_t rowWidth = 1024;
uint32_t dimensions[] = {1, 1, rowWidth};
constexpr auto fixed16 = QNN_DATATYPE_UFIXED_POINT_16;

Qnn_Tensor_t createTensor(const qwen::QnnRuntime& runtime, Qnn_GraphHandle_t graph,
                          const char* name, Qnn_TensorType_t type, Qnn_DataType_t dataType,
                          const Encoding& encoding = {},
                          std::span<uint32_t> shape = dimensions, Qnn_ClientBuffer_t data = {}) {
    Qnn_Tensor_t tensor = QNN_TENSOR_INIT;
    tensor.v1.name = name;
    tensor.v1.type = type;
    tensor.v1.dataType = dataType;
    tensor.v1.rank = static_cast<uint32_t>(shape.size());
    tensor.v1.dimensions = shape.data();
    tensor.v1.clientBuf = data;
    tensor.v1.memType = QNN_TENSORMEMTYPE_RAW;
    if (dataType == fixed16) {
        tensor.v1.quantizeParams.encodingDefinition = QNN_DEFINITION_DEFINED;
        tensor.v1.quantizeParams.quantizationEncoding = QNN_QUANTIZATION_ENCODING_SCALE_OFFSET;
        tensor.v1.quantizeParams.scaleOffsetEncoding = {encoding.scale, encoding.offset};
    }
    qwen::checked(runtime.api.tensorCreateGraphTensor(graph, &tensor), name);
    return tensor;
}

void addNode(const qwen::QnnRuntime& runtime, Qnn_GraphHandle_t graph, const char* type,
             std::span<Qnn_Tensor_t> inputs, Qnn_Tensor_t& output,
             Qnn_Param_t* param = nullptr) {
    Qnn_OpConfig_t operation = QNN_OPCONFIG_INIT;
    operation.v1 = {type, "qti.aisw", type, param ? 1u : 0u, param,
                    static_cast<uint32_t>(inputs.size()), inputs.data(), 1, &output};
    const auto validation = runtime.api.backendValidateOpConfig(runtime.backend, operation);
    std::cout << "validate," << type << ',' << validation << std::endl;
    qwen::checked(validation, type);
    qwen::checked(runtime.api.graphAddNode(graph, operation), "graphAddNode");
}

void probe(qwen::QnnRuntime& runtime, std::string_view mode, Encoding from, Encoding to) {
    qwen::QnnLoadedContext context(runtime);
    qwen::checked(runtime.api.contextCreate(runtime.backend, runtime.device, nullptr, &context.handle),
                  "contextCreate");
    Qnn_GraphHandle_t graph = nullptr;
    qwen::checked(runtime.api.graphCreate(context.handle, "hidden_boundary", nullptr, &graph),
                  "graphCreate");

    auto input = createTensor(runtime, graph, "input", QNN_TENSOR_TYPE_APP_WRITE, fixed16, from);
    const bool recover = mode == "recover";
    auto output = createTensor(runtime, graph, "output", QNN_TENSOR_TYPE_APP_READ,
                               recover ? QNN_DATATYPE_INT_32 : fixed16, to);
    std::vector<uint16_t> codebook;
    uint32_t tableShape[] = {65536};
    uint32_t scalarShape[] = {1, 1, 1};
    float inverse = 1.0f / from.scale;
    float zeroPoint = -static_cast<float>(from.offset);
    if (mode == "qdq") {
        auto physical = createTensor(runtime, graph, "physical", QNN_TENSOR_TYPE_NATIVE,
                                     QNN_DATATYPE_FLOAT_32);
        addNode(runtime, graph, QNN_OP_DEQUANTIZE, {&input, 1}, physical);
        addNode(runtime, graph, QNN_OP_QUANTIZE, {&physical, 1}, output);
    } else if (recover || mode == "gather") {
        auto physical = createTensor(runtime, graph, "physical", QNN_TENSOR_TYPE_NATIVE,
                                     QNN_DATATYPE_FLOAT_32);
        auto centered = createTensor(runtime, graph, "centered", QNN_TENSOR_TYPE_NATIVE,
                                     QNN_DATATYPE_FLOAT_32);
        auto shifted = createTensor(runtime, graph, "shifted", QNN_TENSOR_TYPE_NATIVE,
                                    QNN_DATATYPE_FLOAT_32);
        auto rounded = createTensor(runtime, graph, "rounded", QNN_TENSOR_TYPE_NATIVE,
                                    QNN_DATATYPE_FLOAT_32);
        auto indices = recover ? output : createTensor(runtime, graph, "indices",
                                                        QNN_TENSOR_TYPE_NATIVE, QNN_DATATYPE_INT_32);
        auto reciprocal = createTensor(runtime, graph, "reciprocal", QNN_TENSOR_TYPE_STATIC,
                                       QNN_DATATYPE_FLOAT_32, {}, scalarShape, {&inverse, sizeof(inverse)});
        auto offset = createTensor(runtime, graph, "zero_point", QNN_TENSOR_TYPE_STATIC,
                                   QNN_DATATYPE_FLOAT_32, {}, scalarShape, {&zeroPoint, sizeof(zeroPoint)});
        addNode(runtime, graph, QNN_OP_DEQUANTIZE, {&input, 1}, physical);
        Qnn_Tensor_t mul[] = {physical, reciprocal};
        Qnn_Tensor_t add[] = {centered, offset};
        addNode(runtime, graph, QNN_OP_ELEMENT_WISE_MULTIPLY, mul, centered);
        addNode(runtime, graph, QNN_OP_ELEMENT_WISE_ADD, add, shifted);
        addNode(runtime, graph, QNN_OP_ELEMENT_WISE_ROUND, {&shifted, 1}, rounded);
        addNode(runtime, graph, QNN_OP_CAST, {&rounded, 1}, indices);
        if (!recover) {
            codebook = makeHandoffTable(from, to);
            auto table = createTensor(runtime, graph, "codebook", QNN_TENSOR_TYPE_STATIC, fixed16,
                                      to, tableShape,
                                      {codebook.data(), static_cast<uint32_t>(codebook.size()*sizeof(uint16_t))});
            Qnn_Param_t axis = QNN_PARAM_INIT;
            axis.paramType = QNN_PARAMTYPE_SCALAR;
            axis.name = QNN_OP_GATHER_PARAM_AXIS;
            axis.scalarParam.dataType = QNN_DATATYPE_INT_32;
            axis.scalarParam.int32Value = 0;
            Qnn_Tensor_t gather[] = {table, indices};
            addNode(runtime, graph, QNN_OP_GATHER, gather, output, &axis);
        }
    } else {
        addNode(runtime, graph, QNN_OP_CONVERT, {&input, 1}, output);
    }
    qwen::checked(runtime.api.graphFinalize(graph, nullptr, nullptr), "graphFinalize");
    std::cout << "finalized," << mode << std::endl;

    std::array<uint16_t, rowWidth> original{}, converted{};
    input.v1.clientBuf = {original.data(), sizeof(original)};
    std::array<int32_t, rowWidth> recovered{};
    output.v1.clientBuf = recover ? Qnn_ClientBuffer_t{recovered.data(), sizeof(recovered)}
                                  : Qnn_ClientBuffer_t{converted.data(), sizeof(converted)};
    unsigned mismatches = 0, maxCodeDelta = 0;
    for (size_t start = 0; start < 65536; start += rowWidth) {
        for (size_t i = 0; i < rowWidth; ++i) original[i] = static_cast<uint16_t>(start + i);
        qwen::checked(runtime.api.graphExecute(graph, &input, 1, &output, 1, nullptr, nullptr),
                      "graphExecute");
        for (size_t i = 0; i < rowWidth; ++i) {
            const auto expected = recover ? original[i] : quantize(dequantize(original[i], from), to);
            const auto observed = recover ? recovered[i] : converted[i];
            if (observed == expected) continue;
            const auto delta = static_cast<unsigned>(std::abs(static_cast<int>(observed)-expected));
            maxCodeDelta = std::max(maxCodeDelta, delta);
            if (++mismatches <= 8) {
                std::cout << "mismatch," << original[i] << ',' << expected << ',' << observed << '\n';
            }
        }
    }
    std::cout << "codes," << mode << ",65536," << mismatches << ',' << maxCodeDelta << '\n';
}

}

int main(int argc, char** argv) {
    if (argc != 7) {
        std::cerr << "Usage: probe <QNN runtime> <identity|convert|qdq|recover|gather> <from scale> <from offset>"
                     " <to scale> <to offset>\n";
        return 2;
    }
    try {
        const std::string_view mode(argv[2]);
        if (mode != "identity" && mode != "convert" && mode != "qdq" &&
            mode != "recover" && mode != "gather") return 2;
        const Encoding from{std::stof(argv[3]), std::stoi(argv[4])};
        const Encoding to{std::stof(argv[5]), std::stoi(argv[6])};
        qwen::QnnRuntime runtime(argv[1]);
        probe(runtime, mode, from, mode == "identity" ? from : to);
    } catch (const qwen::QnnError& error) {
        std::cerr << error.operation << ',' << error.status << '\n';
        return 1;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
