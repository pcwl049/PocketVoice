#pragma once

#include "QnnInterface.h"
#include "System/QnnSystemInterface.h"
#include <nlohmann/json.hpp>
#include <cstdint>
#include <dlfcn.h>
#include <fstream>
#include <limits>
#include <string>

namespace stt::qnn {
struct Options {
    bool cache{}, dlbc{}, retain{}, pin{}, audit{};
    static Options read(const std::string& dir) {
        std::ifstream f(dir + "/qnn_ep_options.json");
        if (!f) return {};
        const auto cfg = nlohmann::json::parse(f, nullptr, false);
        auto on = [&](const char* k) {
            auto it = cfg.find(k);
            return it != cfg.end() && it->is_boolean() && it->get<bool>();
        };
        return {on("context_binary_cache"), on("dlbc_weights"), on("vtcm_retention"),
                on("cached_weights"), on("encoding_audit")};
    }
};

// Metadata is borrowed from the model library or a live QnnSystem context.
// Validate the full shape before issuing any client buffer to the SDK.
struct TensorOps {
    static bool validVersion(const Qnn_Tensor_t& t) {
        return t.version == QNN_TENSOR_VERSION_1 || t.version == QNN_TENSOR_VERSION_2;
    }
    static auto tensorName(const Qnn_Tensor_t& t) { return t.version == QNN_TENSOR_VERSION_2 ? t.v2.name : t.v1.name; }
    static auto tensorDataType(const Qnn_Tensor_t& t) { return t.version == QNN_TENSOR_VERSION_2 ? t.v2.dataType : t.v1.dataType; }
    static auto tensorRank(const Qnn_Tensor_t& t) { return t.version == QNN_TENSOR_VERSION_2 ? t.v2.rank : t.v1.rank; }
    static auto tensorDims(const Qnn_Tensor_t& t) { return t.version == QNN_TENSOR_VERSION_2 ? t.v2.dimensions : t.v1.dimensions; }
    static const Qnn_QuantizeParams_t& tensorQuantParams(const Qnn_Tensor_t& t) {
        return t.version == QNN_TENSOR_VERSION_2 ? t.v2.quantizeParams : t.v1.quantizeParams;
    }
    static size_t tensorElementSize(const Qnn_Tensor_t& t) {
        if (!validVersion(t)) return 0;
        switch (tensorDataType(t)) {
        case QNN_DATATYPE_INT_8: case QNN_DATATYPE_UINT_8: case QNN_DATATYPE_BOOL_8:
        case QNN_DATATYPE_UFIXED_POINT_8: case QNN_DATATYPE_SFIXED_POINT_8: return 1;
        case QNN_DATATYPE_INT_16: case QNN_DATATYPE_UINT_16: case QNN_DATATYPE_FLOAT_16:
        case QNN_DATATYPE_UFIXED_POINT_16: case QNN_DATATYPE_SFIXED_POINT_16: return 2;
        case QNN_DATATYPE_INT_32: case QNN_DATATYPE_UINT_32: case QNN_DATATYPE_FLOAT_32:
        case QNN_DATATYPE_UFIXED_POINT_32: case QNN_DATATYPE_SFIXED_POINT_32: return 4;
        case QNN_DATATYPE_INT_64: case QNN_DATATYPE_UINT_64: case QNN_DATATYPE_FLOAT_64: return 8;
        default: return 0;
        }
    }
    static size_t tensorElementCount(const Qnn_Tensor_t& t) {
        const auto bytes = tensorElementSize(t);
        if (!bytes) return 0;
        const size_t max = std::numeric_limits<uint32_t>::max() / bytes;
        const auto rank = tensorRank(t);
        const auto* dims = tensorDims(t);
        if (rank > 32 || (rank && !dims)) return 0;
        size_t count = 1;
        for (uint32_t i = 0; i < rank; ++i) {
            if (!dims[i] || count > max / dims[i]) return 0;
            count *= dims[i];
        }
        return count;
    }
    static bool validTensors(const Qnn_Tensor_t* tensors, uint32_t n) {
        if (!tensors || !n || n > 4096) return false;
        for (uint32_t i = 0; i < n; ++i)
            if (!tensorElementCount(tensors[i])) return false;
        return true;
    }
};

inline const QnnInterface_t* provider(const QnnInterface_t** list, uint32_t count) {
    const QnnInterface_t* best = nullptr;
    for (uint32_t i = 0; list && i < count; ++i) {
        if (!list[i] || list[i]->apiVersion.coreApiVersion.major != QNN_API_VERSION_MAJOR) continue;
        if (list[i]->apiVersion.coreApiVersion.minor >= QNN_API_VERSION_MINOR) return list[i];
        if (!best || list[i]->apiVersion.coreApiVersion.minor > best->apiVersion.coreApiVersion.minor) {
            best = list[i];
        }
    }
    return best;
}

inline bool loadSystem(const std::string& dir, void*& lib, QNN_SYSTEM_INTERFACE_VER_TYPE& api) {
    if (lib) return true;
    const std::string path = dir.empty() ? "libQnnSystem.so" : dir + "/libQnnSystem.so";
    lib = dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
    if (!lib) return false;
    const auto get = reinterpret_cast<decltype(&QnnSystemInterface_getProviders)>(
        dlsym(lib, "QnnSystemInterface_getProviders"));
    const QnnSystemInterface_t** list = nullptr;
    uint32_t count = 0;
    if (get && get(&list, &count) == QNN_SUCCESS) {
        const QnnSystemInterface_t* best = nullptr;
        for (uint32_t i = 0; list && i < count; ++i) {
            if (!list[i] || list[i]->systemApiVersion.major != QNN_SYSTEM_API_VERSION_MAJOR) continue;
            if (list[i]->systemApiVersion.minor >= QNN_SYSTEM_API_VERSION_MINOR) {
                best = list[i];
                break;
            }
            if (!best || list[i]->systemApiVersion.minor > best->systemApiVersion.minor) {
                best = list[i];
            }
        }
        if (best) {
            // Only copy the core v1.0 prefix fields so older runtime libraries
            // with smaller QNN_SYSTEM_INTERFACE_VER_TYPE structs never over-read.
            api = {};
            api.systemContextCreate = best->QNN_SYSTEM_INTERFACE_VER_NAME.systemContextCreate;
            api.systemContextGetBinaryInfo = best->QNN_SYSTEM_INTERFACE_VER_NAME.systemContextGetBinaryInfo;
            api.systemContextGetMetaData = best->QNN_SYSTEM_INTERFACE_VER_NAME.systemContextGetMetaData;
            api.systemContextFree = best->QNN_SYSTEM_INTERFACE_VER_NAME.systemContextFree;
            return true;
        }
    }
    dlclose(lib); lib = nullptr; api = {};
    return false;
}
}  // namespace stt::qnn
