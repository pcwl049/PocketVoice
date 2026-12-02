#include "../qwen3-ar1/quant_io_fast.hpp"

#include <charconv>
#include <chrono>
#include <sys/resource.h>

namespace {
constexpr size_t width = 2048;
#ifndef PV_GLM_CONTEXT_SLOTS
#define PV_GLM_CONTEXT_SLOTS 128
#endif
constexpr size_t contextSlots = PV_GLM_CONTEXT_SLOTS;
static_assert(contextSlots == 128 || contextSlots == 256);
constexpr size_t numHeads = 4;
constexpr size_t headDimension = 128;
constexpr size_t layersPerBlock = 4;
constexpr size_t vocab = 59264;
constexpr int32_t audioToken = 59260;

using qwen::QnnGraph;
using qwen::QnnRuntime;
using Graph = std::unique_ptr<QnnGraph>;
using Path = std::filesystem::path;
using Clock = std::chrono::steady_clock;

double elapsedMs(Clock::time_point start) {
    return std::chrono::duration<double,std::milli>(Clock::now()-start).count();
}

template<typename T>
std::vector<T> readExact(const Path& path, size_t count) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    const auto bytes = count * sizeof(T);
    if (!file || file.tellg() != static_cast<std::streamoff>(bytes)) {
        throw std::runtime_error("Unexpected file size: " + path.string());
    }
    std::vector<T> buffer(count);
    file.seekg(0);
    if (!file.read(reinterpret_cast<char*>(buffer.data()), bytes)) {
        throw std::runtime_error("Cannot read: " + path.string());
    }
    return buffer;
}

void writeValues(const Path& path, std::span<const float> values) {
    std::ofstream file(path,std::ios::binary);
    if (!file.write(reinterpret_cast<const char*>(values.data()),values.size_bytes())) {
        throw std::runtime_error("Cannot write trace: " + path.string());
    }
}

Graph load(QnnRuntime& runtime, const Path& root, const std::string& name) {
    return std::move(QnnGraph::load(runtime,(root / name / "layer0_w8a16.bin").string(),{name}).front());
}

std::string twoDigits(size_t value) {
    return (value < 10 ? "0" : "") + std::to_string(value);
}

void copyValues(std::span<const float> values, TensorBuffer& tensor) {
    if (values.size() != tensor.elements()) {
        throw std::runtime_error("Tensor size mismatch: " + tensor.name);
    }
    encodeFast(values, static_cast<uint16_t*>(tensor.pointer()), encoding(tensor));
}

std::vector<float> valuesOf(const TensorBuffer& tensor) {
    std::vector<float> result(tensor.elements());
    decodeFast(static_cast<const uint16_t*>(tensor.pointer()),result,encoding(tensor));
    return result;
}

std::vector<float> audioGraph(QnnRuntime& runtime, const Path& root, const std::string& name,
                              std::span<const float> values) {
    auto graph = load(runtime,root,name);
    if (graph->inputs.size() != 1 || graph->outputs.size() != 1) {
        throw std::runtime_error("Expected one input and one output: " + name);
    }
    copyValues(values,*graph->inputs.front());
    graph->execute();
    return valuesOf(*graph->outputs.front());
}

struct DecoderBlock {
    Graph graph;
    TensorBuffer& hidden;
    TensorBuffer& cos;
    TensorBuffer& sin;
    TensorBuffer& mask;
    TensorBuffer& output;
    std::vector<std::pair<TensorBuffer*,TensorBuffer*>> cache;

    explicit DecoderBlock(Graph decoder)
        : graph(std::move(decoder)), hidden(named(graph->inputs,"hidden")),
          cos(named(graph->inputs,"cos")), sin(named(graph->inputs,"sin")),
          mask(named(graph->inputs,"attention_mask")), output(named(graph->outputs,"hidden_out")) {
        for (size_t layer = 0; layer < layersPerBlock; ++layer) {
            for (const auto kind : {"key","value"}) {
                const auto suffix = std::string(kind) + '_' + std::to_string(layer);
                auto& past = named(graph->inputs,"past_" + suffix);
                auto& delta = named(graph->outputs,"new_" + suffix);
                if (past.dims != std::vector<uint32_t>{1,numHeads,contextSlots,headDimension} ||
                    delta.dims != std::vector<uint32_t>{1,numHeads,1,headDimension}) {
                    throw std::runtime_error("GLM KV shape mismatch: " + suffix);
                }
                cache.emplace_back(&past,&delta);
            }
        }
        reset();
    }

    void reset() {
        for (const auto& entry : cache) {
            auto& past = *entry.first;
            std::fill_n(static_cast<uint16_t*>(past.pointer()),past.elements(),quantize(0,encoding(past)));
        }
    }

    void run(std::span<float> state, std::span<const float> rotary, std::span<const float> maskValues, size_t pos) {
        copyValues(state,hidden);
        copyValues(rotary.first(headDimension),cos);
        copyValues(rotary.last(headDimension),sin);
        copyValues(maskValues,mask);
        graph->execute();
        for (const auto& [past,delta] : cache) {
            const auto* from = static_cast<const uint16_t*>(delta->pointer());
            auto* to = static_cast<uint16_t*>(past->pointer());
            const auto fromEncoding = encoding(*delta);
            const auto toEncoding = encoding(*past);
            qwen::writeKvPrefix(from, to, numHeads, headDimension, 1, contextSlots, pos, 1,
                [&](const uint16_t* input, uint16_t* output, size_t count) {
                    requantizeFast(input, output, count, fromEncoding, toEncoding);
                });
        }
        if (output.elements() != state.size()) throw std::runtime_error("GLM decoder width mismatch");
        decodeFast(static_cast<const uint16_t*>(output.pointer()),state,encoding(output));
    }
};

size_t parsePositive(std::string_view input) {
    size_t value{};
    const auto [end,error] = std::from_chars(input.data(),input.data()+input.size(),value);
    if (error != std::errc{} || end != input.data()+input.size() || value == 0) {
        throw std::runtime_error("Expected a positive integer");
    }
    return value;
}

void embed(std::ifstream& table, int32_t token, std::span<float> state) {
    if (token < 0 || token >= vocab) throw std::runtime_error("Invalid GLM token");
    std::array<_Float16,width> row;
    table.seekg(static_cast<std::streamoff>(token)*sizeof(row));
    if (!table.read(reinterpret_cast<char*>(row.data()),sizeof(row))) {
        throw std::runtime_error("Cannot read GLM embedding");
    }
    std::copy(row.begin(),row.end(),state.begin());
}
}

int main(int argc, char** argv) try {
    const auto processStart = Clock::now();
    if (argc < 6 || (argc - 3) % 3 != 0) {
        throw std::runtime_error("usage: glm-ar1 RUNTIME BUNDLE FIXTURE PROMPT_TOKENS MAX_NEW_TOKENS [FIXTURE PROMPT_TOKENS MAX_NEW_TOKENS ...]");
    }
    const char* profileMode = std::getenv("PV_GLM_PROFILE");
    const bool profile = profileMode && std::string_view(profileMode) == "1";
    const char* audioReference = std::getenv("PV_GLM_AUDIO_REFERENCE");
    const char* trace = std::getenv("PV_GLM_TRACE");
    size_t traceIndex = 0;
    if (const char* index = std::getenv("PV_GLM_TRACE_TOKEN")) {
        const std::string_view value(index);
        const auto [end, status] = std::from_chars(value.data(), value.data()+value.size(), traceIndex);
        if (!trace || status != std::errc{} || end != value.data()+value.size() || traceIndex >= contextSlots) {
            throw std::runtime_error("PV_GLM_TRACE_TOKEN requires a trace directory and a valid token index");
        }
    }
    const char* decoderOverride = std::getenv("PV_GLM_DECODER_OVERRIDE");
    const bool multipleRequests = argc > 6;
    if (multipleRequests && (trace || audioReference)) {
        throw std::runtime_error("Use one request with PV_GLM_TRACE or PV_GLM_AUDIO_REFERENCE");
    }
    struct Request {
        Path fixture;
        size_t promptSize;
        size_t requested;
    };
    std::vector<Request> requests;
    for (int i = 3; i < argc; i += 3) {
        const size_t promptSize = parsePositive(argv[i+1]);
        if (promptSize >= contextSlots) {
            throw std::runtime_error("GLM prompt exceeds " + std::to_string(contextSlots) + "-slot context");
        }
        requests.push_back({argv[i],promptSize,parsePositive(argv[i+2])});
    }
    const Path root = argv[2];
    const auto norm = readExact<float>(root / "norm.f32",width);
    const auto rope = readExact<float>(root / "rope.f32",contextSlots*2*headDimension);
    std::ifstream table(root / "embedding.fp16", std::ios::binary);

    QnnRuntime runtime(argv[1]);
    std::vector<DecoderBlock> blocks;
    Graph head;
    const auto runRequest = [&](const Request& request, Clock::time_point requestStart) {
        const auto& [fixture, promptSize, requested] = request;
        const auto prompt = readExact<int32_t>(fixture / "prompt.i32",promptSize);
        const auto mel = readExact<float>(fixture / "input_features.f32",128*3000);
        const auto start = Clock::now();
        std::vector<float> audio;
        if (audioReference) {
            audio = readExact<float>(audioReference,375*width);
        } else {
            audio = audioGraph(runtime,root,"glm_encoder_frontend",mel);
            for (size_t layer = 0; layer < 32; layer += 2) {
                audio = audioGraph(runtime,root,"glm_encoder_" + twoDigits(layer) + '_' + twoDigits(layer+1),audio);
            }
            audio = audioGraph(runtime,root,"glm_projector",audio);
        }
        if (trace) writeValues(Path(trace)/"audio.f32",audio);
        if (audio.size() != 375*width) throw std::runtime_error("Unexpected GLM projected audio length");
        std::cout << "audio_ms," << elapsedMs(start) << std::endl;

        const auto decoderStart = Clock::now();
        if (head) {
            for (auto& block : blocks) block.reset();
        } else {
            blocks.reserve(7);
            for (size_t i = 0; i < 7; ++i) {
                const auto graph = "glm_decoder_" + twoDigits(i) + '_' + std::to_string(contextSlots);
                const auto selected = decoderOverride &&
                    std::filesystem::is_regular_file(Path(decoderOverride)/graph/"layer0_w8a16.bin")
                    ? Path(decoderOverride) : root;
                blocks.emplace_back(load(runtime,selected,graph));
            }
            head = load(runtime,root,"glm_head_ar1");
        }
        if (profile) std::cout << "profile_decoder_setup_ms," << elapsedMs(decoderStart) << std::endl;
        auto& logits = named(head->outputs,"logits");
        if (logits.elements() != vocab) throw std::runtime_error("GLM vocabulary size mismatch");
        encoding(logits);
        std::array<float,width> state{};
        std::array<float,contextSlots+1> mask;
        size_t audioRow = 0;
        size_t decoderSteps = 0;
        size_t lastDecoderPosition = 0;
        auto step = [&](size_t pos) {
            mask.fill(-10000.f);
            std::fill_n(mask.begin(),pos,0.f);
            mask.back() = 0.f;
            const std::span<const float> rotary(rope.data()+pos*2*headDimension,2*headDimension);
            for (size_t i = 0; i < blocks.size(); ++i) {
                blocks[i].run(state,rotary,mask,pos);
                if (trace && pos == promptSize-1) {
                    writeValues(Path(trace)/("block-" + std::to_string(i) + ".f32"),state);
                }
            }
            if (profile) {
                ++decoderSteps;
                lastDecoderPosition = pos;
            }
        };
        const auto promptStart = Clock::now();
        for (size_t pos = 0; pos < promptSize; ++pos) {
            if (prompt[pos] == audioToken) {
                if (audioRow == 375) throw std::runtime_error("Too many GLM audio placeholders");
                std::copy_n(audio.data()+audioRow*width,width,state.begin());
                ++audioRow;
            } else {
                embed(table,prompt[pos],state);
            }
            step(pos);
        }
        std::cout << "prefill_ms," << elapsedMs(promptStart) << std::endl;
        const auto decodeStart = Clock::now();
        double firstTokenMs = 0;
        const auto finish = [&](std::string_view stop) {
            const auto decodeMs = elapsedMs(decodeStart);
            const auto requestMs = elapsedMs(requestStart);
            std::cout << "stop," << stop << '\n';
            if (profile) {
                std::cout << "profile_first_token_ms," << firstTokenMs << '\n'
                          << "profile_request_ms," << requestMs << '\n'
                          << "profile_decode_ms," << decodeMs << '\n'
                          << "profile_decoder_steps," << decoderSteps << '\n'
                          << "profile_last_decoder_position," << lastDecoderPosition << '\n';
                struct rusage usage{};
                if (getrusage(RUSAGE_SELF, &usage) == 0) {
                    const auto millis = [](const timeval& stamp) {
                        return stamp.tv_sec * 1000.0 + stamp.tv_usec / 1000.0;
                    };
                    std::cout << "profile_cpu_ms," << millis(usage.ru_utime) + millis(usage.ru_stime) << '\n'
                              << "profile_peak_rss_kib," << usage.ru_maxrss << '\n';
                }
            }
        };
        const auto budget = std::min(requested,contextSlots-promptSize);
        for (size_t i = 0; i < budget; ++i) {
            float sum = 0.f;
            for (const float x : state) sum += x*x;
            const float gain = 1.f/std::sqrt(sum/width+1e-5f);
            for (size_t d = 0; d < width; ++d) state[d] = (state[d]*gain)*norm[d];
            if (trace && i == traceIndex) writeValues(Path(trace)/"head-input.f32",state);
            copyValues(state,named(head->inputs,"hidden"));
            head->execute();
            if (trace && i == traceIndex) writeValues(Path(trace)/"head-logits.f32",valuesOf(logits));
            const auto* codes = static_cast<const uint16_t*>(logits.pointer());
            const int32_t token = std::max_element(codes,codes+vocab)-codes;
            std::cout << "token," << i << ',' << token << std::endl;
            if (profile && i == 0) firstTokenMs = elapsedMs(requestStart);
            if (token == 59246 || token == 59253 || token == 59255) {
                return finish("eos");
            }
            if (i+1 < budget) {
                embed(table,token,state);
                step(promptSize+i);
            }
        }
        return finish(budget < requested ? "capacity" : "limit");
    };
    for (size_t index = 0; index < requests.size(); ++index) {
        const auto requestStart = index == 0 ? processStart : Clock::now();
        if (multipleRequests) std::cout << "request_begin," << index << ',' << requests[index].promptSize << std::endl;
        runRequest(requests[index],requestStart);
        if (multipleRequests) std::cout << "request_end," << index << std::endl;
    }
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
