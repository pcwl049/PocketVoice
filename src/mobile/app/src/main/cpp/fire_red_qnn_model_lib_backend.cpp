#include "fire_red_qnn_model_lib_backend.h"

#ifndef STT_ENGINE_METADATA_ONLY
#include <android/log.h>
#endif

#include <cstring>
#include <cmath>
#include <cstdarg>
#include <algorithm>
#include <chrono>
#include <fstream>
#include <limits>
#include <vector>
#include <dlfcn.h>
#include <memory>
#include <mutex>
#include <array>
#include <cstdio>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/mman.h>
#include <fcntl.h>
#include <cerrno>
#include "firered_ctc_common.h"
#include "HTP/QnnHtpCommon.h"
#include "HTP/QnnHtpGraph.h"
#include "HTP/QnnHtpDevice.h"

// QNN headers (matching qwen3_qnn_backend.cpp)
#include "qnn_common_helpers.h"
#include "QnnInterface.h"
#include "QnnTypes.h"
#include "QnnBackend.h"
#include "QnnContext.h"
#include "QnnGraph.h"
#include "QnnTensor.h"
#include "System/QnnSystemInterface.h"
#include "QnnWrapperUtils.hpp"

#define LOG_TAG "FireRedQnnModelLib"
#ifndef LOGI
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN, LOG_TAG, __VA_ARGS__)
#endif

namespace stt {

namespace {
constexpr int kStaticFrames = 1030;    // fixed time window
constexpr int kFeatDim = 80;           // fbank dim
constexpr int kVocab = 8667;           // CTC vocab

using Clock = std::chrono::steady_clock;

static void qnnLogCallback(const char* fmt, QnnLog_Level_t level,
                           uint64_t timestamp, va_list args) {
    char buf[1024];
    vsnprintf(buf, sizeof(buf), fmt, args);
    switch (level) {
        case QNN_LOG_LEVEL_ERROR:
            LOGE("[QNN] [%lu] %s", static_cast<unsigned long>(timestamp), buf);
            break;
        case QNN_LOG_LEVEL_WARN:
            LOGI("[QNN][W] [%lu] %s", static_cast<unsigned long>(timestamp), buf);
            break;
        default:
            LOGI("[QNN] [%lu] %s", static_cast<unsigned long>(timestamp), buf);
            break;
    }
}
}  // namespace

struct FireRedQnnModelLibBackend::Impl : qnn::TensorOps {
    bool initialized = false;

    // QNN handles
    void* qnnHtpLib = nullptr;
    void* qnnSystemLib = nullptr;
    void* modelLib = nullptr;
    const QnnInterface_t* qnnInterfaceHandle = nullptr;
    QNN_INTERFACE_VER_TYPE qnnInterface{};
    QnnSystemContext_Handle_t systemContext = nullptr;
    struct Mapping {
        void* base = MAP_FAILED;
        size_t size = 0;
        Mapping() = default;
        Mapping(const Mapping&) = delete;
        Mapping& operator=(const Mapping&) = delete;
        ~Mapping() { reset(); }
        void reset() {
            if (base != MAP_FAILED) munmap(base, size);
            base = MAP_FAILED; size = 0;
        }
        bool map(int fd, size_t len, int prot, int flags) {
            reset();
            base = mmap(nullptr, len, prot, flags, fd, 0);
            size = base == MAP_FAILED ? 0 : len;
            return base != MAP_FAILED;
        }
        uint8_t* bytes() const { return static_cast<uint8_t*>(base); }
    } binary; // kept live until the QNN and System contexts have both been freed
    std::vector<std::vector<uint8_t>> inBuffers, outBuffers;
    std::vector<float> padded;
    std::mutex inferenceMutex; // protects reusable staging buffers during graphExecute
    QNN_SYSTEM_INTERFACE_VER_TYPE qnnSystemInterface{};
    Qnn_LogHandle_t logHandle = nullptr;
    Qnn_BackendHandle_t backendHandle = nullptr;
    Qnn_DeviceHandle_t deviceHandle = nullptr;
    Qnn_ContextHandle_t contextHandle = nullptr;
    Qnn_ProfileHandle_t profileHandle = nullptr;

    // composeGraphs
    typedef qnn_wrapper_api::ModelError_t (*ComposeGraphsFn_t)(
        Qnn_BackendHandle_t, QNN_INTERFACE_VER_TYPE, Qnn_ContextHandle_t,
        const qnn_wrapper_api::GraphConfigInfo_t**, uint32_t,
        qnn_wrapper_api::GraphInfo_t***, uint32_t*, bool,
        QnnLog_Callback_t, QnnLog_Level_t);
    typedef qnn_wrapper_api::ModelError_t (*FreeGraphsInfoFn_t)(
        qnn_wrapper_api::GraphInfo_t***, uint32_t);
    ComposeGraphsFn_t composeGraphsFn = nullptr;
    FreeGraphsInfoFn_t freeGraphsInfoFn = nullptr;
    qnn_wrapper_api::GraphInfo_t** graphsInfo = nullptr;
    uint32_t graphsCount = 0;

    // Rendered graph (first graph is our Engine)
    Qnn_GraphHandle_t graph = nullptr;
    std::string graphName;
    std::vector<Qnn_Tensor_t> inputTensors;
    std::vector<Qnn_Tensor_t> outputTensors;
    size_t xTensorIndex = 0;
    size_t logitsTensorIndex = 0;

    // Model metadata (CMVN)
    std::vector<float> cmvnMean;
    std::vector<float> cmvnInv;

    // Tokens
    std::vector<std::string> tokens;

    // Metrics
    int decodeMs = 0;
    std::string backendName = "fire_red_asr2_ctc_qnn(ml)";


    struct Device { uint32_t soc{}, arch{}; bool dlbc{}, vtcm{}; };

    Device deviceInfo() const {
        Device d{};
        const QnnDevice_PlatformInfo_t* info = nullptr;
        if (!qnnInterface.deviceGetPlatformInfo || !qnnInterface.deviceFreePlatformInfo ||
            qnnInterface.deviceGetPlatformInfo(logHandle, &info) != QNN_SUCCESS || !info) return d;
        // No explicit device id was requested. Avoid guessing in multi-device setups.
        if (info->version == QNN_DEVICE_PLATFORM_INFO_VERSION_1 &&
            info->v1.numHwDevices == 1 && info->v1.hwDevices) {
            const auto& hw = info->v1.hwDevices[0];
            if (hw.version == QNN_DEVICE_HARDWARE_DEVICE_INFO_VERSION_1) {
                const auto* ext = hw.v1.deviceInfoExtension;
                if (ext && ext->devType == QNN_HTP_DEVICE_TYPE_ON_CHIP) {
                    const auto& c = ext->onChipDevice;
                    if (c.arch != QNN_HTP_DEVICE_ARCH_UNKNOWN && c.arch != QNN_HTP_DEVICE_ARCH_NONE)
                        d = {c.socModel, static_cast<uint32_t>(c.arch), c.dlbcSupport, c.vtcmSize > 0};
                }
            }
        }
        qnnInterface.deviceFreePlatformInfo(logHandle, info);
        return d;
    }

    bool tune(Qnn_GraphHandle_t g, const qnn::Options& opt, Device dev) {
        const auto ver = qnnInterfaceHandle->apiVersion.backendApiVersion;
        if (!qnnInterface.graphSetConfig || !dev.soc || ver.major != 5) return false;
        auto apply = [&](QnnHtpGraph_OptimizationType_t type) {
            QnnHtpGraph_CustomConfig_t htp = QNN_HTP_GRAPH_CUSTOM_CONFIG_INIT;
            htp.option = QNN_HTP_GRAPH_CONFIG_OPTION_OPTIMIZATION;
            htp.optimizationOption = {type, 1.0f};
            QnnGraph_Config_t cfg = QNN_GRAPH_CONFIG_INIT;
            cfg.option = QNN_GRAPH_CONFIG_OPTION_CUSTOM;
            cfg.customConfig = &htp;
            const QnnGraph_Config_t* list[]{&cfg, nullptr};
            return qnnInterface.graphSetConfig(g, list) == QNN_SUCCESS;
        };
#if QNN_HTP_API_VERSION_MAJOR == 5 && QNN_HTP_API_VERSION_MINOR >= 44
        if (opt.dlbc && (!dev.dlbc || ver.minor < 44 ||
            !apply(QNN_HTP_GRAPH_OPTIMIZATION_TYPE_ENABLE_DLBC_WEIGHTS))) return false;
#else
        if (opt.dlbc) return false;
#endif
#if QNN_HTP_API_VERSION_MAJOR == 5 && QNN_HTP_API_VERSION_MINOR >= 52
        if (opt.retain && (!dev.vtcm || ver.minor < 52 ||
            !apply(QNN_HTP_GRAPH_OPTIMIZATION_TYPE_ENABLE_VTCM_RETENTION))) return false;
        if (opt.pin && (!dev.vtcm || ver.minor < 52 ||
            !apply(QNN_HTP_GRAPH_OPTIMIZATION_TYPE_ENABLE_CACHED_WEIGHTS))) return false;
#else
        if (opt.retain || opt.pin) return false;
#endif
        return true;
    }

    // The deployed 1030-frame FireRed model pack exceeds 700 MiB.
    // Keep payload page-aligned and file-backed; no second model-sized heap allocation.
    static constexpr size_t maxBinary = size_t{1} << 30;
    static constexpr size_t payloadOffset = 16384;
    static constexpr char cacheName[] = "/firered-context-v1.bin";
    static uint64_t digest(const void* data, size_t len) {
        uint64_t h = 14695981039346656037ull;
        const auto* bytes = static_cast<const unsigned char*>(data);
        for (size_t i = 0; i < len; ++i) h = (h ^ bytes[i]) * 1099511628211ull;
        return h;
    }

    std::string cacheKey(const std::string& path, Device dev, const qnn::Options& o) const {
        const char* build = nullptr;
        struct stat st{};
        if (!dev.soc || !dev.arch || !qnnInterface.backendGetBuildId ||
            qnnInterface.backendGetBuildId(&build) != QNN_SUCCESS || !build || !*build ||
            stat(path.c_str(), &st) || st.st_size <= 0) return {};
        std::array<char, 65536> prefix;
        const size_t n = std::min<int64_t>(prefix.size(), st.st_size);
        std::ifstream file(path, std::ios::binary);
        if (!file.read(prefix.data(), n)) return {};
        return nlohmann::json::array({1, path, st.st_size, st.st_mtim.tv_sec, st.st_mtim.tv_nsec,
            digest(prefix.data(), n), build, dev.soc, dev.arch, o.dlbc, o.retain, o.pin}).dump();
    }

    bool bind(Qnn_GraphHandle_t g, const char* name, const Qnn_Tensor_t* in, uint32_t ni,
              const Qnn_Tensor_t* out, uint32_t no) {
        if (!g || !validTensors(in, ni) || !validTensors(out, no)) return false;
        // Keep the model-lib convention: named ports when present, otherwise
        // the first port. Auxiliary inputs use zero buffers just as on cold start.
        size_t x = 0, lp = 0;
        for (uint32_t i = 0; i < ni; ++i) {
            const char* n = tensorName(in[i]);
            if (n && std::strcmp(n, "x") == 0) x = i;
        }
        for (uint32_t i = 0; i < no; ++i) {
            const char* n = tensorName(out[i]);
            if (n && (!std::strcmp(n, "log_probs") || !std::strcmp(n, "log_probs_0"))) lp = i;
        }
        auto supported = [](const Qnn_Tensor_t& t) {
            auto type = tensorDataType(t);
            if (type == QNN_DATATYPE_FLOAT_32 || type == QNN_DATATYPE_FLOAT_16) return true;
            if (type != QNN_DATATYPE_UFIXED_POINT_8 && type != QNN_DATATYPE_UFIXED_POINT_16) return false;
            const auto& q = tensorQuantParams(t);
            return q.encodingDefinition == QNN_DEFINITION_DEFINED &&
                   q.quantizationEncoding == QNN_QUANTIZATION_ENCODING_SCALE_OFFSET &&
                   std::isfinite(q.scaleOffsetEncoding.scale) && q.scaleOffsetEncoding.scale > 0;
        };
        // The staged 1030x80 graph produces 256x8667. Older model-libs
        // expose different static time axes: preserve their clamped copy and
        // valid-frame behavior rather than demanding the deployed time length.
        if (!supported(in[x]) || !supported(out[lp]) ||
            tensorElementCount(out[lp]) < kVocab || tensorElementCount(out[lp]) % kVocab) return false;
        graph = g; graphName = name ? name : "";
        inputTensors.assign(in, in + ni); outputTensors.assign(out, out + no);
        xTensorIndex = x; logitsTensorIndex = lp;
        return true;
    }

    void clearContext() {
        graph = nullptr; graphName.clear(); inputTensors.clear(); outputTensors.clear();
        inBuffers.clear(); outBuffers.clear(); padded.clear();
        if (graphsInfo && freeGraphsInfoFn) freeGraphsInfoFn(&graphsInfo, graphsCount);
        graphsInfo = nullptr; graphsCount = 0;
        if (contextHandle) qnnInterface.contextFree(contextHandle, nullptr);
        contextHandle = nullptr;
        if (systemContext) qnnSystemInterface.systemContextFree(systemContext);
        systemContext = nullptr;
        binary.reset();
    }

    // Single bounded envelope: schema marker, identity length, payload length,
    // payload checksum, identity bytes, serialized QNN context (little-endian Android).
    bool restore(const std::string& dir, const std::string& libs, const std::string& key) {
        if (!qnnInterface.contextCreateFromBinary || !qnnInterface.graphRetrieve) return false;
        const auto path = dir + cacheName;
        const int fd = open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
        if (fd < 0) return false;
        struct stat st{};
        const bool valid = fstat(fd, &st) == 0 && S_ISREG(st.st_mode) &&
            st.st_size > static_cast<off_t>(payloadOffset) &&
            st.st_size <= static_cast<off_t>(payloadOffset + maxBinary) &&
            binary.map(fd, static_cast<size_t>(st.st_size), PROT_READ | PROT_WRITE, MAP_PRIVATE);
        close(fd);
        if (!valid) return false;
        std::array<uint64_t,4> hdr{};
        std::memcpy(hdr.data(), binary.bytes(), sizeof(hdr));
        auto* payload = binary.bytes() + payloadOffset;
        size_t length = binary.size - payloadOffset;
        if (hdr[0] != magic || hdr[1] != key.size() || hdr[1] > 8192 ||
            hdr[2] != length || std::memcmp(binary.bytes() + sizeof(hdr), key.data(), key.size()) ||
            digest(payload, length) != hdr[3]) return false;
        if (!qnn::loadSystem(libs, qnnSystemLib, qnnSystemInterface) ||
            !qnnSystemInterface.systemContextCreate || !qnnSystemInterface.systemContextGetBinaryInfo ||
            !qnnSystemInterface.systemContextFree ||
            qnnSystemInterface.systemContextCreate(&systemContext) != QNN_SUCCESS) return false;
        const QnnSystemContext_BinaryInfo_t* info = nullptr;
        Qnn_ContextBinarySize_t infoSize = 0;
        if (qnnSystemInterface.systemContextGetBinaryInfo(systemContext, payload,
            length, &info, &infoSize) != QNN_SUCCESS || !info) return false;
        const auto single = [](const auto& bi) { return bi.numGraphs == 1 ? bi.graphs : nullptr; };
        const QnnSystemContext_GraphInfo_t* gi = nullptr;
        switch (info->version) {
        case QNN_SYSTEM_CONTEXT_BINARY_INFO_VERSION_1: gi = single(info->contextBinaryInfoV1); break;
        case QNN_SYSTEM_CONTEXT_BINARY_INFO_VERSION_2: gi = single(info->contextBinaryInfoV2); break;
        case QNN_SYSTEM_CONTEXT_BINARY_INFO_VERSION_3: gi = single(info->contextBinaryInfoV3); break;
        default: break;
        }
        if (!gi || qnnInterface.contextCreateFromBinary(backendHandle, deviceHandle, nullptr,
            payload, length, &contextHandle, nullptr) != QNN_SUCCESS) return false;
        const auto retrieve = [&](const auto& g) {
            Qnn_GraphHandle_t h = nullptr;
            return g.graphName && qnnInterface.graphRetrieve(contextHandle, g.graphName, &h) == QNN_SUCCESS &&
                bind(h, g.graphName, g.graphInputs, g.numGraphInputs, g.graphOutputs, g.numGraphOutputs);
        };
        switch (gi->version) {
        case QNN_SYSTEM_CONTEXT_GRAPH_INFO_VERSION_1: return retrieve(gi->graphInfoV1);
        case QNN_SYSTEM_CONTEXT_GRAPH_INFO_VERSION_2: return retrieve(gi->graphInfoV2);
        case QNN_SYSTEM_CONTEXT_GRAPH_INFO_VERSION_3: return retrieve(gi->graphInfoV3);
        default: return false;
        }
    }

    static constexpr uint64_t magic = 0x315854434e4e5150ull;
    void save(const std::string& dir, const std::string& key) const {
        if (!qnnInterface.contextGetBinarySize || !qnnInterface.contextGetBinary || key.size() > 8192) return;
        Qnn_ContextBinarySize_t size = 0, used = 0;
        if (qnnInterface.contextGetBinarySize(contextHandle, &size) != QNN_SUCCESS ||
            !size || size > maxBinary) return;
        const std::string path = dir + cacheName;
        std::string tmp = path + ".XXXXXX";
        const int fd = mkstemp(tmp.data());
        if (fd == -1) return;
        // Reserve real blocks before writing through mmap; ENOSPC becomes a
        // cache miss instead of SIGBUS. Filesystems unable to reserve are skipped.
        const size_t total = payloadOffset + static_cast<size_t>(size);
        Mapping map;
        bool ok = posix_fallocate(fd, 0, total) == 0 &&
                  map.map(fd, total, PROT_READ | PROT_WRITE, MAP_SHARED);
        if (ok) {
            auto* payload = map.bytes() + payloadOffset;
            ok = qnnInterface.contextGetBinary(contextHandle, payload, size, &used) == QNN_SUCCESS &&
                 used && used <= size;
            if (ok) {
                const std::array<uint64_t,4> hdr{magic, key.size(), used, digest(payload, used)};
                std::memcpy(map.bytes(), hdr.data(), sizeof(hdr));
                std::memcpy(map.bytes() + sizeof(hdr), key.data(), key.size());
            }
            map.reset();  // never access the mapping after shrinking the file
            if (ok) ok = ftruncate(fd, payloadOffset + used) == 0 && fsync(fd) == 0;
        }
        if (close(fd)) ok = false;
        if (!ok || std::rename(tmp.c_str(), path.c_str())) unlink(tmp.c_str());
        else LOGI("stored FireRed context cache (%zu bytes)", static_cast<size_t>(used));
    }
    // ---- tensor helpers (mirror qwen3_qnn_backend.cpp) ----
    static float dequantize(const Qnn_Tensor_t& t, const void* raw, size_t idx) {
        const auto& qp = tensorQuantParams(t);
        if (qp.encodingDefinition == QNN_DEFINITION_DEFINED &&
            qp.quantizationEncoding == QNN_QUANTIZATION_ENCODING_SCALE_OFFSET) {
            const float scale = qp.scaleOffsetEncoding.scale;
            const int32_t offset = qp.scaleOffsetEncoding.offset;
            switch (tensorDataType(t)) {
                case QNN_DATATYPE_UFIXED_POINT_8: {
                    const auto* p = reinterpret_cast<const uint8_t*>(raw);
                    return (static_cast<float>(p[idx]) + offset) * scale;
                }
                case QNN_DATATYPE_UFIXED_POINT_16: {
                    const auto* p = reinterpret_cast<const uint16_t*>(raw);
                    return (static_cast<float>(p[idx]) + offset) * scale;
                }
                default: break;
            }
        }
        switch (tensorDataType(t)) {
            case QNN_DATATYPE_FLOAT_16: {
                const auto* p = reinterpret_cast<const uint16_t*>(raw);
                // minimal half-float -> float
                uint16_t h = p[idx];
                uint32_t sign = h & 0x8000u;
                uint32_t exp = (h >> 10) & 0x1fu;
                uint32_t mant = h & 0x3ffu;
                float f = 0.0f;
                if (exp == 0 && mant == 0) {
                    f = 0.0f;
                } else if (exp == 31) {
                    f = mant ? std::nanf("") : INFINITY;
                } else if (exp == 0) {
                    f = std::ldexp(static_cast<float>(mant), -24);
                } else {
                    f = std::ldexp(static_cast<float>(mant | 0x400u), static_cast<int>(exp) - 25);
                }
                return sign ? -f : f;
            }
            case QNN_DATATYPE_FLOAT_32: {
                const auto* p = reinterpret_cast<const float*>(raw);
                return p[idx];
            }
            default: return 0.0f;
        }
    }
    static uint16_t floatToHalf(float f) {
        uint32_t x;
        std::memcpy(&x, &f, 4);
        uint32_t sign = (x >> 16) & 0x8000u;
        int32_t exp = static_cast<int32_t>((x >> 23) & 0xffu) - 127 + 15;
        uint32_t mant = x & 0x7fffffu;
        if (exp <= 0) {
            if (exp < -10) return static_cast<uint16_t>(sign);
            mant = (mant | 0x800000u) >> (1 - exp);
            return static_cast<uint16_t>(sign | (mant >> 13));
        } else if (exp >= 31) {
            return static_cast<uint16_t>(sign | 0x7c00u | (mant ? 0x200u : 0));
        }
        return static_cast<uint16_t>(sign | (static_cast<uint32_t>(exp) << 10) | (mant >> 13));
    }
    static void setClientBufRaw(Qnn_Tensor_t& t, void* data, uint32_t size) {
        if (t.version == QNN_TENSOR_VERSION_2) {
            t.v2.memType = QNN_TENSORMEMTYPE_RAW;
            t.v2.clientBuf.data = data;
            t.v2.clientBuf.dataSize = size;
        } else {
            t.v1.memType = QNN_TENSORMEMTYPE_RAW;
            t.v1.clientBuf.data = data;
            t.v1.clientBuf.dataSize = size;
        }
    }
    static void writeFloatInputToTensor(const float* src, size_t count,
                                        const Qnn_Tensor_t& tensor, void* dst) {
        if (!src || !dst) return;
        const size_t tensorCount = tensorElementCount(tensor);
        const size_t copyCount = std::min(count, tensorCount);
        switch (tensorDataType(tensor)) {
            case QNN_DATATYPE_FLOAT_32: {
                std::memset(dst, 0, tensorCount * sizeof(float));
                std::memcpy(dst, src, copyCount * sizeof(float));
                return;
            }
            case QNN_DATATYPE_FLOAT_16: {
                auto* out = reinterpret_cast<uint16_t*>(dst);
                std::fill(out, out + tensorCount, static_cast<uint16_t>(0));
                for (size_t i = 0; i < copyCount; ++i) out[i] = floatToHalf(src[i]);
                return;
            }
            case QNN_DATATYPE_UFIXED_POINT_8: {
                auto* out = reinterpret_cast<uint8_t*>(dst);
                const auto& params = tensorQuantParams(tensor);
                const float scale = params.encodingDefinition == QNN_DEFINITION_DEFINED &&
                            params.quantizationEncoding == QNN_QUANTIZATION_ENCODING_SCALE_OFFSET
                        ? params.scaleOffsetEncoding.scale
                        : 1.0f;
                const int32_t offset = params.encodingDefinition == QNN_DEFINITION_DEFINED &&
                            params.quantizationEncoding == QNN_QUANTIZATION_ENCODING_SCALE_OFFSET
                        ? params.scaleOffsetEncoding.offset
                        : 0;
                std::fill(out, out + tensorCount, static_cast<uint8_t>(0));
                for (size_t i = 0; i < copyCount; ++i) {
                    float q = src[i] / scale - offset;
                    out[i] = static_cast<uint8_t>(std::max(0.0f, std::min(255.0f, q)));
                }
                return;
            }
            case QNN_DATATYPE_UFIXED_POINT_16: {
                auto* out = reinterpret_cast<uint16_t*>(dst);
                const auto& params = tensorQuantParams(tensor);
                const float scale = params.encodingDefinition == QNN_DEFINITION_DEFINED &&
                            params.quantizationEncoding == QNN_QUANTIZATION_ENCODING_SCALE_OFFSET
                        ? params.scaleOffsetEncoding.scale
                        : 1.0f;
                const int32_t offset = params.encodingDefinition == QNN_DEFINITION_DEFINED &&
                            params.quantizationEncoding == QNN_QUANTIZATION_ENCODING_SCALE_OFFSET
                        ? params.scaleOffsetEncoding.offset
                        : 0;
                std::fill(out, out + tensorCount, static_cast<uint16_t>(0));
                for (size_t i = 0; i < copyCount; ++i) {
                    float q = src[i] / scale - offset;
                    out[i] = static_cast<uint16_t>(std::max(0.0f, std::min(65535.0f, q)));
                }
                return;
            }
            default: {
                std::memset(dst, 0, tensorCount * tensorElementSize(tensor));
                return;
            }
        }
    }
};

FireRedQnnModelLibBackend::FireRedQnnModelLibBackend() : m_impl(std::make_unique<Impl>()) {}
FireRedQnnModelLibBackend::~FireRedQnnModelLibBackend() { release(); }

bool FireRedQnnModelLibBackend::init(const std::string& modelDir,
                                     const std::string& qnnLibDir) {
    Impl& im = *m_impl;
    release(); // also clear borrowed graph metadata and previous device state

    if (!firered::loadTokens(modelDir + "/tokens.txt", im.tokens)) {
        LOGE("invalid or missing FireRed token table"); return false;
    }

    // ---- CMVN from model metadata file (same as firered_ctc backend) ----
    // The ORT backend reads cmvn from model.onnx metadata; the model-lib has no
    // metadata, so read from an optional cmvn.txt in the model dir.
    {
        std::ifstream cf(modelDir + "/cmvn.txt");
        if (cf.is_open()) {
            float v;
            bool mean = true;
            im.cmvnMean.clear();
            im.cmvnInv.clear();
            while (cf >> v) {
                if (mean) im.cmvnMean.push_back(v);
                else im.cmvnInv.push_back(v);
                if (im.cmvnMean.size() == kFeatDim) mean = false;
            }
            if (im.cmvnMean.size() != kFeatDim || im.cmvnInv.size() != kFeatDim) {
                LOGE("malformed cmvn.txt"); return false;
            }
            LOGI("cmvn loaded: mean=%zu inv=%zu", im.cmvnMean.size(), im.cmvnInv.size());
        } else {
            LOGI("no cmvn.txt found; using identity");
            im.cmvnInv.assign(kFeatDim, 1.0f);
            im.cmvnMean.assign(kFeatDim, 0.0f);
        }
    }

    // ---- Load QNN HTP backend ----
    std::string qnnHtpPath = qnnLibDir + "/libQnnHtp.so";
    im.qnnHtpLib = dlopen(qnnHtpPath.c_str(), RTLD_NOW | RTLD_GLOBAL);
    if (!im.qnnHtpLib) {
        LOGE("Failed to load libQnnHtp.so: %s", dlerror());
        return false;
    }
    LOGI("Loaded libQnnHtp.so");

    typedef Qnn_ErrorHandle_t (*QnnInterface_getProvidersFn_t)(
        const QnnInterface_t*** providerList, uint32_t* numProviders);
    auto getProviders = (QnnInterface_getProvidersFn_t)dlsym(im.qnnHtpLib, "QnnInterface_getProviders");
    if (!getProviders) {
        LOGE("Failed to find QnnInterface_getProviders: %s", dlerror());
        release();
        return false;
    }
    const QnnInterface_t** providerList = nullptr;
    uint32_t numProviders = 0;
    Qnn_ErrorHandle_t err = getProviders(&providerList, &numProviders);
    if (err != QNN_SUCCESS || numProviders == 0 || !providerList) {
        LOGE("QnnInterface_getProviders failed: err=%lu", (unsigned long)err);
        release();
        return false;
    }
    im.qnnInterfaceHandle = qnn::provider(providerList, numProviders);
    if (!im.qnnInterfaceHandle) { release(); return false; }
    im.qnnInterface = im.qnnInterfaceHandle->QNN_INTERFACE_VER_NAME;
    LOGI("QNN interface obtained: backend=%u", im.qnnInterfaceHandle->backendId);

    if (!im.qnnInterface.backendCreate || !im.qnnInterface.contextCreate ||
        !im.qnnInterface.graphExecute || !im.qnnInterface.graphFinalize ||
        !im.qnnInterface.contextFree || !im.qnnInterface.backendFree) {
        LOGE("critical QNN function pointers missing");
        release();
        return false;
    }

    // ---- QNN logging ----
    if (im.qnnInterface.logCreate) {
        err = im.qnnInterface.logCreate(qnnLogCallback, QNN_LOG_LEVEL_INFO, &im.logHandle);
        if (err != QNN_SUCCESS) LOGW("QnnLog_create failed: %lu (non-fatal)", (unsigned long)err);
    }

    // ---- Create backend ----
    err = im.qnnInterface.backendCreate(im.logHandle, nullptr, &im.backendHandle);
    if (err != QNN_SUCCESS) {
        LOGE("QnnBackend_create failed: %lu", (unsigned long)err);
        release();
        return false;
    }
    LOGI("QNN backend created");

    // ---- Create device (SM8735) ----
    if (im.qnnInterface.deviceCreate) {
        err = im.qnnInterface.deviceCreate(im.logHandle, nullptr, &im.deviceHandle);
        if (err != QNN_SUCCESS && err != QNN_DEVICE_ERROR_UNSUPPORTED_FEATURE) {
            LOGE("QnnDevice_create failed: %lu", (unsigned long)err);
            release();
            return false;
        }
        LOGI("QNN device created (err=%lu)", (unsigned long)err);
    }

    const auto options = qnn::Options::read(modelDir);
    const auto modelLibPath = modelDir + "/libmodel.so";
    const auto device = (options.cache || options.dlbc || options.retain || options.pin)
        ? im.deviceInfo() : Impl::Device{};
    std::string key;
    if (options.cache) {
        key = im.cacheKey(modelLibPath, device, options);
        if (!key.empty()) {
            try {
                if (im.restore(modelDir, qnnLibDir, key)) {
                    im.initialized = true;
                    im.backendName = "fire_red_asr2_ctc_qnn";
                    LOGI("FireRed context cache hit"); return true;
                }
            } catch (const std::exception& e) { LOGW("cache read skipped: %s", e.what()); }
            im.clearContext();
            LOGI("FireRed context cache miss; composing graph");
        } else LOGI("cache disabled: missing model/runtime/device identity");
    }

    // ---- Load libmodel.so ----
    im.modelLib = dlopen(modelLibPath.c_str(), RTLD_NOW | RTLD_GLOBAL);
    if (!im.modelLib) {
        LOGE("Failed to load %s: %s", modelLibPath.c_str(), dlerror());
        release();
        return false;
    }
    LOGI("Loaded %s", modelLibPath.c_str());

    im.composeGraphsFn = (Impl::ComposeGraphsFn_t)dlsym(im.modelLib, "QnnModel_composeGraphs");
    if (!im.composeGraphsFn) {
        LOGE("Failed to find QnnModel_composeGraphs: %s", dlerror());
        release();
        return false;
    }
    im.freeGraphsInfoFn = (Impl::FreeGraphsInfoFn_t)dlsym(im.modelLib, "QnnModel_freeGraphsInfo");
    LOGI("composeGraphs function found");

    if (!im.freeGraphsInfoFn) { release(); return false; }
    const bool tune = options.dlbc || options.retain || options.pin;
    auto compose = [&](bool applyOptions) {
        if (im.qnnInterface.contextCreate(im.backendHandle, im.deviceHandle, nullptr,
                                          &im.contextHandle) != QNN_SUCCESS) return false;
        const auto rc = im.composeGraphsFn(im.backendHandle, im.qnnInterface, im.contextHandle,
            nullptr, 0, &im.graphsInfo, &im.graphsCount, false, qnnLogCallback, QNN_LOG_LEVEL_INFO);
        if (rc != qnn_wrapper_api::MODEL_NO_ERROR || !im.graphsInfo || !im.graphsCount)
            return false;
        for (uint32_t index = 0; index < im.graphsCount; ++index) {
            const auto* gi = im.graphsInfo[index];
            if (!gi || !gi->graph) continue;
            if (applyOptions && !im.tune(gi->graph, options, device)) return false;
            if (im.qnnInterface.graphFinalize(gi->graph, nullptr, nullptr) != QNN_SUCCESS) continue;
            if (im.bind(gi->graph, gi->graphName, gi->inputTensors, gi->numInputTensors,
                        gi->outputTensors, gi->numOutputTensors)) return true;
        }
        return false;
    };
    if (!compose(tune)) {
        im.clearContext();
        if (!tune || !compose(false)) { release(); return false; }
        LOGW("requested graph options unsupported; restored default graph");
        key.clear(); // never cache baseline under a tuned key
    }
    if (!key.empty() && im.graphsCount == 1) {
        try { im.save(modelDir, key); }
        catch (const std::exception& e) { LOGW("cache write skipped: %s", e.what()); }
    }

    im.initialized = true;
    im.backendName = "fire_red_asr2_ctc_qnn";  // real HTP, no _cpu
    LOGI("backend ready (%s)", im.backendName.c_str());
    return true;
}

bool FireRedQnnModelLibBackend::recognize(const float* fbank, int frames,
                                          std::string* text) {
    if (!m_impl || !fbank || frames <= 0 || !text) return false;
    Impl& im = *m_impl;
    std::scoped_lock lock(im.inferenceMutex);
    if (!im.initialized || !im.graph) return false;
    text->clear();

    try {
        const int realT = frames;
        const int padT = std::min(realT, static_cast<int>(kStaticFrames));

        // x tensor layout is {1, 1030, 80} = TIME-FIRST (NTF, as exported by the
        // QAIRT converter with --input_layout x NTF). Input fbank comes in as
        // [time=T][feature=80]; feed it directly (column-addressable, no
        // transpose needed). Audio longer than 1030 frames is truncated.
        auto& xBuf = im.padded;
        xBuf.assign(static_cast<size_t>(kStaticFrames) * kFeatDim, 0.0f);
        std::memcpy(xBuf.data(), fbank, static_cast<size_t>(padT) * kFeatDim * sizeof(float));
        if (realT > kStaticFrames) {
            LOGE("audio %d frames exceeds static window %d, truncating tail",
                 realT, kStaticFrames);
        }

        // ---- bind input ----
        auto& inBuffers = im.inBuffers;
        inBuffers.resize(im.inputTensors.size());
        std::vector<Qnn_Tensor_t> inputs = im.inputTensors;  // copy
        for (size_t i = 0; i < inputs.size(); i++) {
            const size_t bytes = Impl::tensorElementCount(inputs[i]) *
                                 Impl::tensorElementSize(inputs[i]);
            inBuffers[i].resize(bytes);
            if (i != im.xTensorIndex) std::fill(inBuffers[i].begin(), inBuffers[i].end(), 0);
            if (i == im.xTensorIndex) {
                Impl::writeFloatInputToTensor(xBuf.data(), xBuf.size(),
                                              inputs[i], inBuffers[i].data());
            }
            Impl::setClientBufRaw(inputs[i], inBuffers[i].data(),
                                  static_cast<uint32_t>(bytes));
        }

        // ---- bind output ----
        auto& outBuffers = im.outBuffers;
        outBuffers.resize(im.outputTensors.size());
        std::vector<Qnn_Tensor_t> outputs = im.outputTensors;  // copy
        for (size_t i = 0; i < outputs.size(); i++) {
            const size_t bytes = Impl::tensorElementCount(outputs[i]) *
                                 Impl::tensorElementSize(outputs[i]);
            outBuffers[i].resize(bytes, 0);
            Impl::setClientBufRaw(outputs[i], outBuffers[i].data(),
                                  static_cast<uint32_t>(bytes));
        }

        // ---- execute ----
        const auto t0 = Clock::now();
        Qnn_ErrorHandle_t err = im.qnnInterface.graphExecute(
            im.graph,
            inputs.data(), static_cast<uint32_t>(inputs.size()),
            outputs.data(), static_cast<uint32_t>(outputs.size()),
            im.profileHandle, nullptr);
        const auto t1 = Clock::now();
        im.decodeMs = static_cast<int>(std::chrono::duration_cast<std::chrono::milliseconds>(
            t1 - t0).count());
        if (err != QNN_SUCCESS) {
            LOGE("graphExecute failed: %lu", (unsigned long)err);
            return false;
        }

        // ---- read log_probs + CTC greedy decode ----
        const auto& lpTensor = outputs[im.logitsTensorIndex];
        const size_t outCount = Impl::tensorElementCount(lpTensor);
        const size_t outFrames = outCount / kVocab;  // 256
        const auto valid = std::min<size_t>(outFrames, (static_cast<size_t>(realT) + 3) / 4);
        const auto* raw = outBuffers[im.logitsTensorIndex].data();
        firered::decode(valid, kVocab, [&](size_t i) { return Impl::dequantize(lpTensor, raw, i); },
                        im.tokens, *text);
        return true;
    } catch (const std::exception& e) {
        LOGE("recognize failed: %s", e.what());
        return false;
    }
}

bool FireRedQnnModelLibBackend::isInitialized() const {
    return m_impl && m_impl->initialized && m_impl->graph;
}
const std::string& FireRedQnnModelLibBackend::backendName() const { return m_impl->backendName; }
int FireRedQnnModelLibBackend::lastDecodeMs() const { return m_impl->decodeMs; }
bool FireRedQnnModelLibBackend::qnnActive() const { return m_impl->initialized; }

bool FireRedQnnModelLibBackend::cmvn(const float** mean, const float** invStd,
                                     int* dim) const {
    if (!m_impl || m_impl->cmvnMean.empty()) return false;
    *mean = m_impl->cmvnMean.data();
    *invStd = m_impl->cmvnInv.data();
    *dim = static_cast<int>(m_impl->cmvnMean.size());
    return true;
}

void FireRedQnnModelLibBackend::release() {
    if (!m_impl) return;
    Impl& im = *m_impl;
    std::scoped_lock lock(im.inferenceMutex);
    im.clearContext();
    if (im.modelLib) { dlclose(im.modelLib); im.modelLib = nullptr; }
    if (im.deviceHandle && im.qnnInterface.deviceFree) {
        im.qnnInterface.deviceFree(im.deviceHandle);
        im.deviceHandle = nullptr;
    }
    if (im.backendHandle && im.qnnInterface.backendFree) {
        im.qnnInterface.backendFree(im.backendHandle);
        im.backendHandle = nullptr;
    }
    if (im.logHandle && im.qnnInterface.logFree) {
        im.qnnInterface.logFree(im.logHandle);
        im.logHandle = nullptr;
    }
    if (im.qnnSystemLib) { dlclose(im.qnnSystemLib); im.qnnSystemLib = nullptr; }
    if (im.qnnHtpLib) { dlclose(im.qnnHtpLib); im.qnnHtpLib = nullptr; }
    im.qnnSystemInterface = {};
    im.qnnInterface = {};
    im.qnnInterfaceHandle = nullptr;
    im.decodeMs = 0;
    im.cmvnMean.clear(); im.cmvnInv.clear(); im.tokens.clear();
    im.initialized = false;
}

}  // namespace stt