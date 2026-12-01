
#include "qwen3_ar1_backend.h"

#include "quant_io_power.hpp"
#include "qwen_mel.hpp"
#include "qwen_mel_radix.hpp"

#include <android/log.h>
#include <android/thermal.h>
#include <QnnSignal.h>
#include <sys/system_properties.h>

#include <chrono>
#include <limits>
#include <thread>
#include <variant>

namespace stt {
namespace {

constexpr size_t vocabSize = 151936;
constexpr size_t tileSize = 8192;
constexpr size_t blockCount = 7;
constexpr size_t prefillRows = 64;
constexpr int sampleRate = 16000;
constexpr unsigned maxNewTokens = 64;
constexpr char tag[] = "Qwen3Ar1";

struct DecodeCancelled {};

class RequestCancellation {
public:
    RequestCancellation(qwen::QnnRuntime& runtime, const std::atomic<bool>* keepRunning)
        : runtime_(runtime), keepRunning_(keepRunning) {
        check();
        const auto supported = runtime_.api.propertyHasCapability;
        if (!keepRunning_ || !supported || !runtime_.api.signalCreate || !runtime_.api.signalTrigger ||
            !runtime_.api.signalFree ||
            supported(QNN_PROPERTY_GRAPH_SUPPORT_EXECUTE_SIGNAL) != QNN_PROPERTY_SUPPORTED ||
            supported(QNN_PROPERTY_SIGNAL_SUPPORT_ABORT) != QNN_PROPERTY_SUPPORTED) return;

        QnnSignal_Config_t abort = QNN_SIGNAL_CONFIG_INIT;
        abort.option = QNN_SIGNAL_CONFIG_OPTION_ABORT;
        const QnnSignal_Config_t* config[] = {&abort, nullptr};
        if (runtime_.api.signalCreate(runtime_.backend, config, &signal_) != QNN_SUCCESS) {
            signal_ = nullptr;
            return;
        }
        try {
            watcher_ = std::jthread([this](std::stop_token stop) {
                while (!stop.stop_requested()) {
                    if (!keepRunning_->load()) {
                        const auto status = runtime_.api.signalTrigger(signal_);
                        if (status != QNN_SIGNAL_ERROR_SIGNAL_IDLE) return;
                    }
                    std::this_thread::sleep_for(std::chrono::milliseconds(2));
                }
            });
        } catch (const std::system_error&) {
            runtime_.api.signalFree(signal_);
            signal_ = nullptr;
        }
    }

    RequestCancellation(const RequestCancellation&) = delete;

    ~RequestCancellation() {
        if (!signal_) return;
        watcher_.request_stop();
        watcher_.join();
        runtime_.api.signalFree(signal_);
    }

    void check() const {
        if (keepRunning_ && !keepRunning_->load()) throw DecodeCancelled{};
    }

    void execute(qwen::QnnGraph& graph) const {
        check();
        try {
            graph.execute(signal_);
        } catch (const qwen::QnnError& error) {
            if (error.status == QNN_GRAPH_ERROR_ABORTED && keepRunning_ && !keepRunning_->load()) {
                __android_log_print(ANDROID_LOG_INFO, tag, "AR1 active QNN graph aborted");
                throw DecodeCancelled{};
            }
            throw;
        }
        check();
    }

private:
    qwen::QnnRuntime& runtime_;
    const std::atomic<bool>* keepRunning_;
    Qnn_SignalHandle_t signal_ = nullptr;
    std::jthread watcher_;
};

template<typename T>
std::vector<T> readArray(const std::filesystem::path& path) {
    const auto bytes = std::filesystem::file_size(path);
    if (bytes % sizeof(T)) throw std::runtime_error("Invalid tensor file: " + path.string());
    std::vector<T> data(bytes / sizeof(T));
    std::ifstream file(path, std::ios::binary);
    if (!file.read(reinterpret_cast<char*>(data.data()), bytes)) {
        throw std::runtime_error("Cannot read " + path.string());
    }
    return data;
}

void encode(std::span<const float> values, TensorBuffer& tensor) {
    if (values.size() != tensor.elements()) throw std::runtime_error("Invalid input: " + tensor.name);
    const auto enc = encoding(tensor);
    auto* data = static_cast<uint16_t*>(tensor.pointer());
    for (size_t i = 0; i < values.size(); ++i) data[i] = quantize(values[i], enc);
}

void decode(const TensorBuffer& tensor, std::span<float> values) {
    if (values.size() != tensor.elements()) throw std::runtime_error("Invalid output: " + tensor.name);
    const auto enc = encoding(tensor);
    const auto* data = static_cast<const uint16_t*>(tensor.pointer());
    for (size_t i = 0; i < values.size(); ++i) values[i] = dequantize(data[i], enc);
}

bool useTurbo() {
    // Use the system thermal status without requiring API 30 at app startup.
    static void* const thermalLibrary = dlopen("libandroid.so", RTLD_NOW | RTLD_LOCAL);
    if (!thermalLibrary) return false;
    static const auto acquire = reinterpret_cast<AThermalManager* (*)()>(
        dlsym(thermalLibrary, "AThermal_acquireManager"));
    static const auto getStatus = reinterpret_cast<AThermalStatus (*)(AThermalManager*)>(
        dlsym(thermalLibrary, "AThermal_getCurrentThermalStatus"));
    static const auto release = reinterpret_cast<void (*)(AThermalManager*)>(
        dlsym(thermalLibrary, "AThermal_releaseManager"));
    if (!acquire || !release || !getStatus) return false;
    auto* manager = acquire();
    if (!manager) return false;
    const auto status = getStatus(manager);
    release(manager);
    return status == ATHERMAL_STATUS_NONE || status == ATHERMAL_STATUS_LIGHT;
}

class UtteranceVote {
public:
    UtteranceVote(qwen::QnnRuntime& runtime, bool nominalOnly, bool disablePolling) {
        QnnDevice_Infrastructure_t infra = nullptr;
        if (!runtime.api.deviceGetInfrastructure ||
            runtime.api.deviceGetInfrastructure(&infra) != QNN_SUCCESS ||
            !infra || infra->infraType != QNN_HTP_DEVICE_INFRASTRUCTURE_TYPE_PERF) return;
        perf_ = &infra->perfInfra;
        if (!perf_->createPowerConfigId || !perf_->setPowerConfig || !perf_->destroyPowerConfigId ||
            perf_->createPowerConfigId(0, 0, &id_) != QNN_SUCCESS) {
            perf_ = nullptr;
            return;
        }
        const bool turbo = !nominalOnly && useTurbo();
        if (turbo && clockVote(DCVS_VOLTAGE_VCORNER_TURBO)) {
            if (disablePolling) {
                __android_log_print(ANDROID_LOG_INFO, tag, "HTP vote turbo, RPC polling disabled for validation");
                return;
            }
            QnnHtpPerfInfrastructure_PowerConfig_t control{};
            control.option = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_RPC_CONTROL_LATENCY;
            control.rpcControlLatencyConfig = 100;
            if (apply(control)) {
                pollingRequested_ = true;
                if (poll(9999)) {
                    __android_log_print(ANDROID_LOG_INFO, tag, "HTP vote turbo, RPC polling 9999 us");
                    return;
                }
                clearPolling();
            }
        }
        const bool accepted = clockVote(DCVS_VOLTAGE_VCORNER_NOM);
        __android_log_print(accepted ? ANDROID_LOG_INFO : ANDROID_LOG_WARN, tag,
                            "HTP nominal vote %s", accepted ? "accepted" : "rejected");
    }

    ~UtteranceVote() {
        if (!perf_) return;
        clearPolling();
        if (perf_->destroyPowerConfigId(id_) != QNN_SUCCESS) {
            __android_log_print(ANDROID_LOG_WARN, tag, "Failed to release HTP vote");
        }
    }

    UtteranceVote(const UtteranceVote&) = delete;
    UtteranceVote& operator=(const UtteranceVote&) = delete;

private:
    QnnHtpDevice_PerfInfrastructure_t* perf_ = nullptr;
    uint32_t id_ = 0;
    bool pollingRequested_ = false;

    bool apply(const QnnHtpPerfInfrastructure_PowerConfig_t& option) const {
        const QnnHtpPerfInfrastructure_PowerConfig_t* configs[] = {&option, nullptr};
        return perf_->setPowerConfig(id_, configs) == QNN_SUCCESS;
    }

    bool poll(uint32_t us) const {
        QnnHtpPerfInfrastructure_PowerConfig_t config{};
        config.option = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_RPC_POLLING_TIME;
        config.rpcPollingTimeConfig = us;
        return apply(config);
    }

    void clearPolling() {
        if (pollingRequested_) {
            pollingRequested_ = !poll(0);
            __android_log_print(pollingRequested_ ? ANDROID_LOG_WARN : ANDROID_LOG_INFO,
                                tag, "HTP RPC polling reset %s", pollingRequested_ ? "failed" : "to 0");
        }
    }

    bool clockVote(QnnHtpPerfInfrastructure_VoltageCorner_t corner) const {
        QnnHtpPerfInfrastructure_PowerConfig_t config{};
        config.option = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
        auto& vote = config.dcvsV3Config;
        vote.contextId = id_;
        vote.setDcvsEnable = 1;
        vote.dcvsEnable = 0;
        vote.powerMode = QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_PERFORMANCE_MODE;
        vote.setSleepLatency = 1;
        vote.sleepLatency = 40;
        vote.setBusParams = 1;
        vote.busVoltageCornerMin = vote.busVoltageCornerTarget = vote.busVoltageCornerMax = corner;
        vote.setCoreParams = 1;
        vote.coreVoltageCornerMin = vote.coreVoltageCornerTarget = vote.coreVoltageCornerMax = corner;
        return apply(config);
    }
};

class DecoderBlock {
public:
    DecoderBlock(std::unique_ptr<qwen::QnnGraph> graph, const std::filesystem::path& seedDir,
                 size_t slots, size_t rows)
        : graph_(std::move(graph)), slots_(slots), rows_(rows),
          hidden_(named(graph_->inputs, "hidden")), cosine_(named(graph_->inputs, "cos")),
          sine_(named(graph_->inputs, "sin")), mask_(named(graph_->inputs, "attention_mask")),
          output_(named(graph_->outputs, "hidden_out")) {
        size_t cacheIndex = 0;
        for (size_t layer = 0; layer < 4; ++layer) {
            for (const char* kind : {"key", "value"}) {
                const auto suffix = std::string(kind) + "_" + std::to_string(layer);
                auto& history = named(graph_->inputs, "past_" + suffix);
                auto& delta = named(graph_->outputs, "new_" + suffix);
                if (history.dims != std::vector<uint32_t>{1, heads, static_cast<uint32_t>(slots), headWidth} ||
                    delta.dims != std::vector<uint32_t>{1, heads, static_cast<uint32_t>(rows), headWidth}) {
                    throw std::runtime_error("Unexpected AR1/AR64 KV layout");
                }
                auto& cache = cache_[cacheIndex++];
                cache.history = static_cast<uint16_t*>(history.pointer());
                cache.delta = static_cast<const uint16_t*>(delta.pointer());
                cache.historyEncoding = encoding(history);
                cache.deltaEncoding = encoding(delta);
                const auto seed = readArray<float>(seedDir / (delta.name + ".raw"));
                if (seed.size() != cache.seed.size()) throw std::runtime_error("Unexpected AR1 KV seed size");
                for (size_t i = 0; i < seed.size(); ++i) {
                    cache.seed[i] = quantize(seed[i], cache.historyEncoding);
                }
            }
        }
    }

    void reset() {
        for (auto& cache : cache_) {
            std::fill_n(cache.history, heads * slots_ * headWidth, quantize(0, cache.historyEncoding));
            for (size_t head = 0; head < heads; ++head) {
                std::copy_n(cache.seed.data() + head * headWidth, headWidth,
                            cache.history + head * slots_ * headWidth);
            }
        }
    }

    void run(std::span<float> hidden, std::span<const float> cos, std::span<const float> sin,
             std::span<const float> mask, size_t pos, size_t valid,
             const RequestCancellation& cancellation, DecoderBlock* continuation = nullptr) {
        encode(hidden, hidden_);
        encode(cos, cosine_);
        encode(sin, sine_);
        encode(mask, mask_);
        cancellation.execute(*graph_);
        for (size_t i = 0; i < cache_.size(); ++i) {
            store(cache_[i], cache_[i], pos, valid);
            if (continuation) store(cache_[i], continuation->cache_[i], pos, valid);
        }
        decode(output_, hidden);
    }

private:
    struct Cache {
        uint16_t* history = nullptr;
        const uint16_t* delta = nullptr;
        Encoding historyEncoding{};
        Encoding deltaEncoding{};
        std::array<uint16_t, heads * headWidth> seed{};
    };

    std::unique_ptr<qwen::QnnGraph> graph_;
    size_t slots_, rows_;
    TensorBuffer &hidden_, &cosine_, &sine_, &mask_, &output_;
    std::array<Cache, 8> cache_{};

    void store(const Cache& source, Cache& target, size_t pos, size_t valid) const {
        for (size_t head = 0; head < heads; ++head) {
            const auto* from = source.delta + head * rows_ * headWidth;
            auto* to = target.history + (head * slots_ + pos) * headWidth;
            for (size_t i = 0; i < valid * headWidth; ++i) {
                to[i] = quantize(dequantize(from[i], source.deltaEncoding), target.historyEncoding);
            }
        }
    }
};

} // namespace

struct Qwen3Ar1Backend::Impl {
    using Mel = std::variant<qwen::MelFeatures, qwen_radix::MelFeatures>;

    Impl(const std::filesystem::path& bundle, const std::string& runtimeDir,
         size_t width, size_t slots)
        : width(width), slots(slots), audioWidth(width == 1024 ? 896 : 1024),
          traceEnabled(std::filesystem::is_regular_file(bundle / "ar1-trace.txt")),
          nominalOnly(std::filesystem::is_regular_file(bundle / "ar1-nominal-only.txt")),
          disablePolling(std::filesystem::is_regular_file(bundle / "ar1-disable-polling.txt")),
#if STT_QWEN_STARTUP_PROBES
          graphFailureMarker(bundle / "ar1-inject-graph-failure-once.txt"),
#endif
          rope(readArray<float>(bundle / "rope.raw")), norm(readArray<float>(bundle / "norm.raw")),
          prefix(readArray<int32_t>(bundle / "prefix.i32")), suffix(readArray<int32_t>(bundle / "suffix.i32")),
          mel(loadMel(bundle, width)), runtime(runtimeDir, true, traceEnabled ? +[](const char* stage) {
              __android_log_print(ANDROID_LOG_INFO, tag, "AR1 trace: %s", stage);
          } : nullptr), table(bundle / "embedding.fp16", std::ios::binary),
          halfRow(width), headRow(width), decodeMask(slots + 1),
          prefillStates(prefillRows * width), prefillMask(prefillRows * (slots + prefillRows)) {
        if (rope.size() != slots * 2 * headWidth || norm.size() != width ||
            prefix.empty() || suffix.empty() || prefix.size() + suffix.size() + 1 >= slots ||
            !table || std::filesystem::file_size(bundle / "embedding.fp16") != vocabSize * width * sizeof(_Float16)) {
            throw std::runtime_error("Qwen3 AR1 assets do not match bundle variant");
        }
        trace("load CNN");
        cnn = std::move(qwen::QnnGraph::load(runtime, (bundle / "audio_cnn.bin").string(), {"layer0_ar1"}).front());
        trace("load encoder window");
        window = std::move(qwen::QnnGraph::load(runtime, (bundle / "audio_window.bin").string(), {"layer0_ar1"}).front());
        trace("load head");
        head = std::move(qwen::QnnGraph::load(runtime, (bundle / "head.bin").string(), {"layer0_ar1"}).front());
        blocks.reserve(blockCount);
        prefill.reserve(blockCount);
        for (size_t idx = 0; idx < blockCount; ++idx) {
            const auto index = std::to_string(idx);
            if (traceEnabled) {
                __android_log_print(ANDROID_LOG_INFO, tag, "AR1 trace: load decoder block %zu", idx);
            }
            auto graphs = qwen::QnnGraph::load(runtime, (bundle / ("shared-" + index + ".bin")).string(),
                                              {"layer0_ar1", "decoder_ar64"});
            blocks.emplace_back(std::move(graphs[0]), bundle / ("block-" + index), slots, 1);
            prefill.emplace_back(std::move(graphs[1]), bundle / ("block-" + index), slots, prefillRows);
        }
    }

    std::vector<int> transcribe(std::span<const float> pcm, const std::atomic<bool>* keepRunning) {
        const RequestCancellation cancellation(runtime, keepRunning);
        const auto maxSamples = static_cast<size_t>(sampleRate * (width == 1024 ? 8 : 24));
        if (pcm.empty() || pcm.size() > maxSamples) throw std::runtime_error("Audio outside validated AR1 range");
        trace("request start");
        UtteranceVote vote(runtime, nominalOnly, disablePolling);
        trace("vote returned");
#if STT_QWEN_STARTUP_PROBES
        if (std::filesystem::remove(graphFailureMarker)) {
            throw qwen::QnnError("injected graphExecute failure", QNN_COMMON_ERROR_GENERAL);
        }
#endif
        for (auto& block : blocks) {
            cancellation.check();
            block.reset();
        }
        for (auto& block : prefill) {
            cancellation.check();
            block.reset();
        }

        trace("KV reset complete");
        const auto prompt = assemblePrompt(pcm, cancellation);
        trace("audio encoding complete");
        const size_t positions = prompt.size() / width;
        if (positions < 2 || positions >= slots) throw std::runtime_error("AR1 prompt exceeds context");
        const auto limit = std::min<size_t>(maxNewTokens, slots - positions);
        std::vector<float> hidden(width);
        trace("prefill start");
        runPrefill(prompt, hidden, cancellation);
        trace("prefill complete");

        std::vector<int> tokens;
        tokens.reserve(limit);
        for (size_t i = 0; i < limit; ++i) {
            cancellation.check();
            if (i) {
                embed(tokens.back(), hidden);
                runAr1(hidden, positions + i - 1, cancellation);
            }
            trace(i ? "decode head start" : "first head start");
            const auto token = selectToken(hidden, cancellation);
            cancellation.check();
            trace(i ? "decode head complete" : "first head complete");
            tokens.push_back(token);
            if (token == 151643 || token == 151645) return tokens;
        }
        throw std::runtime_error("AR1 token budget exhausted before EOS");
    }

    void trace(const char* stage) const {
        if (traceEnabled) __android_log_print(ANDROID_LOG_INFO, tag, "AR1 trace: %s", stage);
    }

    const size_t width, slots, audioWidth;
    const bool traceEnabled, nominalOnly, disablePolling;
#if STT_QWEN_STARTUP_PROBES
    const std::filesystem::path graphFailureMarker;
#endif
    std::vector<float> rope, norm;
    std::vector<int32_t> prefix, suffix;
    Mel mel;
    qwen::QnnRuntime runtime;
    std::ifstream table;
    std::vector<_Float16> halfRow;
    std::vector<float> headRow;
    std::vector<float> decodeMask, prefillStates, prefillMask;
    std::unique_ptr<qwen::QnnGraph> cnn, window, head;
    std::vector<DecoderBlock> blocks, prefill;

    static Mel loadMel(const std::filesystem::path& bundle, size_t width) {
        const auto path = bundle / "mel_filters.f32";
        if (width == 1024) return Mel(std::in_place_type<qwen::MelFeatures>, path.c_str());
        return Mel(std::in_place_type<qwen_radix::MelFeatures>, path.c_str());
    }

    void embed(int32_t token, std::span<float> out) {
        if (token < 0 || token >= static_cast<int32_t>(vocabSize)) {
            throw std::runtime_error("Token outside embedding table");
        }
        const auto bytes = width * sizeof(_Float16);
        table.seekg(static_cast<std::streamoff>(token) * bytes);
        if (!table.read(reinterpret_cast<char*>(halfRow.data()), bytes)) {
            throw std::runtime_error("Cannot read embedding row");
        }
        for (size_t i = 0; i < width; ++i) out[i] = static_cast<float>(halfRow[i]);
    }

    void appendEmbedding(int32_t token, std::vector<float>& out) {
        const auto start = out.size();
        out.resize(start + width);
        embed(token, std::span(out).subspan(start, width));
    }

    std::vector<float> assemblePrompt(std::span<const float> pcm, const RequestCancellation& cancellation) {
        cancellation.check();
        size_t frames = 0;
        const auto features = std::visit([&](auto& extractor) {
            return extractor.compute(pcm.data(), pcm.size(), frames);
        }, mel);
        std::vector<float> packed;
        std::vector<float> cnnOut(13 * audioWidth);
        for (size_t start = 0; start < frames; start += 100) {
            cancellation.check();
            std::array<float, 128 * 100> input{};
            for (size_t m = 0; m < 128; ++m) {
                for (size_t row = 0; row < 100; ++row) {
                    input[m * 100 + row] = features[(start + row) * 128 + m];
                }
            }
            encode(input, named(cnn->inputs, "mel"));
            trace("audio CNN start");
            cancellation.execute(*cnn);
            trace("audio CNN complete");
            decode(named(cnn->outputs, "audio_hidden"), cnnOut);
            const auto n = (std::min<size_t>(100, frames - start) + 7) / 8;
            packed.insert(packed.end(), cnnOut.begin(), cnnOut.begin() + n * audioWidth);
        }

        const auto audioTokens = packed.size() / audioWidth;
        if (prefix.size() + audioTokens + suffix.size() >= slots) {
            throw std::runtime_error("AR1 audio prompt exceeds context");
        }
        std::vector<float> result;
        result.reserve((prefix.size() + audioTokens + suffix.size()) * width);
        for (const auto token : prefix) appendEmbedding(token, result);
        for (size_t from = 0; from < audioTokens; from += 104) {
            cancellation.check();
            const auto count = std::min<size_t>(104, audioTokens - from);
            std::vector<float> input(104 * audioWidth), output(104 * width);
            std::array<float, 104> mask{};
            std::copy_n(packed.data() + from * audioWidth, count * audioWidth, input.data());
            std::fill(mask.begin() + count, mask.end(), -10000.0f);
            encode(input, named(window->inputs, "hidden"));
            encode(mask, named(window->inputs, "key_mask"));
            trace("audio window start");
            cancellation.execute(*window);
            trace("audio window complete");
            decode(named(window->outputs, "audio_hidden"), output);
            result.insert(result.end(), output.begin(), output.begin() + count * width);
        }
        for (const auto token : suffix) appendEmbedding(token, result);
        return result;
    }

    void runAr1(std::span<float> hidden, size_t pos, const RequestCancellation& cancellation) {
        std::fill(decodeMask.begin(), decodeMask.begin() + pos, 0.0f);
        std::fill(decodeMask.begin() + pos, decodeMask.begin() + slots, -10000.0f);
        decodeMask.back() = 0.0f;
        const std::span cos(rope.data() + pos * 2 * headWidth, headWidth);
        const std::span sin(rope.data() + pos * 2 * headWidth + headWidth, headWidth);
        for (size_t i = 0; i < blocks.size(); ++i) {
            if (traceEnabled) {
                __android_log_print(ANDROID_LOG_INFO, tag, "AR1 trace: decode %zu block %zu start", pos, i);
            }
            blocks[i].run(hidden, cos, sin, decodeMask, pos, 1, cancellation);
        }
        trace("decode blocks complete");
    }

    void runPrefill(std::span<const float> prompt, std::span<float> hidden,
                    const RequestCancellation& cancellation) {
        const auto positions = prompt.size() / width;
        for (size_t pos = 1; pos < positions; pos += prefillRows) {
            const auto valid = std::min(prefillRows, positions - pos);
            std::fill(prefillStates.begin(), prefillStates.end(), 0.0f);
            std::copy_n(prompt.data() + pos * width, valid * width, prefillStates.data());
            std::array<float, prefillRows * headWidth> cos{}, sin{};
            const auto maskWidth = slots + prefillRows;
            std::fill(prefillMask.begin(), prefillMask.end(), -10000.0f);
            for (size_t row = 0; row < prefillRows; ++row) {
                const auto* ropeRow = rope.data() + std::min(pos + row, slots - 1) * 2 * headWidth;
                std::copy_n(ropeRow, headWidth, cos.data() + row * headWidth);
                std::copy_n(ropeRow + headWidth, headWidth, sin.data() + row * headWidth);
                auto* maskRow = prefillMask.data() + row * maskWidth;
                std::fill_n(maskRow, pos, 0.0f);
                std::fill_n(maskRow + slots, row + 1, 0.0f);
            }
            for (size_t i = 0; i < prefill.size(); ++i) {
                prefill[i].run(prefillStates, cos, sin, prefillMask, pos, valid, cancellation, &blocks[i]);
            }
            std::copy_n(prefillStates.data() + (valid - 1) * width, width, hidden.data());
        }
    }

    int selectToken(std::span<const float> hidden, const RequestCancellation& cancellation) {
        encode(hidden, named(head->inputs, "hidden"));
        cancellation.execute(*head);
        const auto& scores = named(head->outputs, "tile_scores");
        const auto& indices = named(head->outputs, "tile_positions");
        if (indices.data_type() != QNN_DATATYPE_INT_32 || indices.elements() != scores.elements()) {
            throw std::runtime_error("Invalid AR1 head output");
        }
        const auto* local = static_cast<const int32_t*>(indices.pointer());
        float meanSq = 0.0f;
        for (const float value : hidden) meanSq += value * value / width;
        const float inverse = 1.0f / std::sqrt(meanSq + 0.000001f);
        float best = -std::numeric_limits<float>::infinity();
        int bestId = -1;
        for (size_t tile = 0; tile < indices.elements(); ++tile) {
            if (local[tile] < 0 || local[tile] >= static_cast<int32_t>(tileSize)) {
                throw std::runtime_error("Invalid AR1 tile winner");
            }
            const int token = static_cast<int>(tile * tileSize) + local[tile];
            embed(token, headRow);
            float score = 0.0f;
            for (size_t i = 0; i < width; ++i) score += headRow[i] * hidden[i] * inverse * norm[i];
            if (score > best) {
                best = score;
                bestId = token;
            }
        }
        if (bestId < 0) throw std::runtime_error("Empty AR1 head");
        return bestId;
    }
};

Qwen3Ar1Backend::Qwen3Ar1Backend() = default;
Qwen3Ar1Backend::~Qwen3Ar1Backend() = default;

bool Qwen3Ar1Backend::init(const std::string& modelDir, const std::string& runtimeDir) {
    impl_.reset();
    char device[PROP_VALUE_MAX]{};
    __system_property_get("ro.soc.model", device);
    if (std::string_view(device) != "SM8735" || runtimeDir.empty()) return false;
    try {
        std::ifstream marker(std::filesystem::path(modelDir) / "qwen3_ar1.txt");
        std::string variant;
        marker >> variant;
        if (variant == "06-128") impl_ = std::make_unique<Impl>(modelDir, runtimeDir, 1024, 128);
        else if (variant == "17-128") impl_ = std::make_unique<Impl>(modelDir, runtimeDir, 2048, 128);
        else if (variant == "17-256") impl_ = std::make_unique<Impl>(modelDir, runtimeDir, 2048, 256);
    } catch (const qwen::QnnError& error) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "Init %s: %llu", error.operation,
                            static_cast<unsigned long long>(error.status));
    } catch (const std::exception& error) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "Init: %s", error.what());
    }
    return impl_ != nullptr;
}

std::optional<std::vector<int>> Qwen3Ar1Backend::transcribe(std::span<const float> audio,
                                                           const std::atomic<bool>* keepRunning) {
    if (!impl_) return std::nullopt;
    try {
        return impl_->transcribe(audio, keepRunning);
    } catch (const DecodeCancelled&) {
        __android_log_print(ANDROID_LOG_INFO, tag, "AR1 request cancelled");
        return std::nullopt;
    } catch (const qwen::QnnError& error) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "Decode %s: %llu", error.operation,
                            static_cast<unsigned long long>(error.status));
    } catch (const std::exception& error) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "Decode: %s", error.what());
    }
    return std::nullopt;
}

}
