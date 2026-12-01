#include <arm_neon.h>
#if PV_KV_CAPACITY == 256
#include "quant_io_256.hpp"
#else
#include "quant_io_fast.hpp"
#endif
#include "greedy_verification.hpp"
#include <limits>
#include <string_view>
#include <thread>

const int seedMode = [] {
    const char* value = std::getenv("PV_QWEN_SEED_MODE");
    return value && value[0] == '2' ? 2 : (value && value[0] == '1' ? 1 : 0);
}();

const bool headNeon = std::getenv("PV_AR1_HEAD_NEON") != nullptr;
const bool profileBlocks = std::getenv("PV_AR1_PROFILE_BLOCKS") != nullptr;

constexpr size_t modelWidth = 2048;
constexpr size_t blockCount = 7;
constexpr size_t layersPerBlock = 4;
constexpr size_t tileSize = 8192;
constexpr size_t vocabularySize = 151936;
using Row = std::array<float, modelWidth>;
using Clock = std::chrono::steady_clock;

#include "ar1_handoff.hpp"

struct PhaseMs {
    double prefillGraph = 0;
    double decodeGraph = 0;
    double blockHost = 0;
    double headGraph = 0;
    double headHost = 0;
    std::array<double, blockCount> prefillBlocks{};
    std::array<double, blockCount> decodeBlocks{};
};
PhaseMs phase;

double ms(Clock::time_point start) {
    return std::chrono::duration<double,std::milli>(Clock::now()-start).count();
}

template<class Value>
std::vector<Value> readBinary(const std::filesystem::path& path) {
    const auto size = std::filesystem::file_size(path);
    if (size % sizeof(Value)) {
        throw std::runtime_error("Invalid bytes in " + path.string());
    }
    std::vector<Value> values(size / sizeof(Value));
    std::ifstream stream(path,std::ios::binary);
    if (!stream.read(reinterpret_cast<char*>(values.data()),size)) {
        throw std::runtime_error("Cannot read " + path.string());
    }
    return values;
}

void encode(std::span<const float> values, TensorBuffer& tensor) {
    if (values.size() != tensor.elements()) {
        throw std::runtime_error("Unexpected input size for " + tensor.name);
    }
    auto* out = static_cast<uint16_t*>(tensor.pointer());
    const auto enc = encoding(tensor);
    if (fastIo) {
        encodeFast(values, out, enc);
        return;
    }
    for (size_t i = 0; i < values.size(); ++i) {
        out[i] = quantize(values[i], enc);
    }
}

void decode(TensorBuffer& tensor, std::span<float> values) {
    if (values.size() != tensor.elements()) {
        throw std::runtime_error("Unexpected output size for " + tensor.name);
    }
    const auto* in = static_cast<const uint16_t*>(tensor.pointer());
    const auto enc = encoding(tensor);
    if (fastIo) {
        decodeFast(in, values, enc);
        return;
    }
    for (size_t i = 0; i < values.size(); ++i) {
        values[i] = dequantize(in[i], enc);
    }
}

class Block {
public:
    Block(qwen::QnnRuntime& runtime, const std::filesystem::path& path,
          const std::filesystem::path& seed, const std::string& graphName)
        : Block(std::move(qwen::QnnGraph::load(runtime,path.string(),{graphName}).front()),seed) {}

    Block(std::unique_ptr<qwen::QnnGraph> graph, const std::filesystem::path& seed,
          const std::filesystem::path& secondSeed = {})
        : graph_(std::move(graph)) {
        hidden_ = &named(graph_->inputs,"hidden");
        cos_ = &named(graph_->inputs,"cos");
        sin_ = &named(graph_->inputs,"sin");
        mask_ = &named(graph_->inputs,"attention_mask");
        output_ = &named(graph_->outputs,"hidden_out");
        for (size_t layer = 0; layer < layersPerBlock * (secondSeed.empty() ? 1 : 2); ++layer) {
            for (const std::string kind : {"key", "value"}) {
                const auto suffix = kind + "_" + std::to_string(layer);
                auto& history = named(graph_->inputs,"past_" + suffix);
                auto& delta = named(graph_->outputs,"new_" + suffix);
                cache_.emplace_back(&history,&delta);
                const auto local = kind + "_" + std::to_string(layer % layersPerBlock);
                seedPaths_.push_back((layer < layersPerBlock ? seed : secondSeed) / ("new_" + local + ".raw"));
            }
        }
        reset(true);
    }

    void reset(bool first = false) {
        if (fastIo || seedMode) {
            if (seeds_.empty()) {
                for (const auto& historyPair : cache_) {
                auto* history = historyPair.first;
                    auto values = readBinary<float>(seedPaths_[&historyPair - cache_.data()]);
                    if (values.size() != heads * headWidth ||
                        history->dims != std::vector<uint32_t>{1, heads, capacity, headWidth}) {
                        throw std::runtime_error("Invalid prefix KV");
                    }
                    std::array<uint16_t, heads * headWidth> codes{};
                    const auto enc = encoding(*history);
                    if (fastIo) {
                        encodeFast(values, codes.data(), enc);
                    } else {
                        for (size_t i = 0; i < values.size(); ++i) {
                            codes[i] = quantize(values[i], enc);
                        }
                    }
                    seeds_.push_back(codes);
                }
            }
            for (size_t index = 0; index < cache_.size(); ++index) {
                auto& history = *cache_[index].first;
                auto* cache = static_cast<uint16_t*>(history.pointer());
                if (first || seedMode != 2) {
                    std::fill_n(cache, history.elements(), quantize(0, encoding(history)));
                }
                for (size_t h=0;h<heads;++h) {
                    std::copy_n(seeds_[index].data()+h*headWidth,headWidth,cache+h*capacity*headWidth);
                }
            }
            return;
        }
        for (const auto& historyPair : cache_) {
                auto* history = historyPair.first;
            auto values = readBinary<float>(seedPaths_[&historyPair - cache_.data()]);
            if (values.size() != heads * headWidth ||
                history->dims != std::vector<uint32_t>{1, heads, capacity, headWidth}) {
                throw std::runtime_error("Invalid prefix KV");
            }
            const auto enc = encoding(*history);
            auto* cache = static_cast<uint16_t*>(history->pointer());
            std::fill_n(cache,history->elements(),quantize(0,enc));
            for (size_t h=0;h<heads;++h) {
                for (size_t j=0;j<headWidth;++j) {
                    cache[h*capacity*headWidth+j]=quantize(values[h*headWidth+j],enc);
                }
            }
        }
    }

    void prepareHandoff(const Block& next) {
        if (output_->dims != next.hidden_->dims) {
            throw std::runtime_error("AR1 hidden handoff layout mismatch");
        }
        handoff_ = makeHandoffTable(encoding(*output_), encoding(*next.hidden_));
    }

    double run(std::span<float> hidden,std::span<const float> cos,std::span<const float> sin,
             std::span<const float> mask,size_t position,size_t valid=1, Block* continuation=nullptr,size_t continuationOffset=0,
             bool inputReady=false, Block* next=nullptr) {
        const auto start = Clock::now();
        if (!inputReady) encode(hidden,*hidden_);
        encode(cos,*cos_);
        encode(sin,*sin_);
        encode(mask,*mask_);
        const auto graphStart = Clock::now();
        graph_->execute();
        const auto graphMs = ms(graphStart);
        (continuation ? phase.prefillGraph : phase.decodeGraph) += graphMs;
        for (size_t index = 0; index < cache_.size(); ++index) {
            const auto& [history,delta] = cache_[index];
            updateCache(*history,*delta,position,valid);
            if (continuation) {
                updateCache(*continuation->cache_[continuationOffset+index].first,*delta,position,valid);
            }
        }
        if (next) {
            transferHidden(static_cast<const uint16_t*>(output_->pointer()),
                           static_cast<uint16_t*>(next->hidden_->pointer()),
                           output_->elements(), handoff_);
        } else {
            decode(*output_,hidden);
        }
        phase.blockHost += ms(start) - graphMs;
        return graphMs;
    }

private:
    std::unique_ptr<qwen::QnnGraph> graph_;
    std::vector<std::filesystem::path> seedPaths_;
    std::vector<std::array<uint16_t, heads * headWidth>> seeds_;
    std::vector<uint16_t> handoff_;
    TensorBuffer *hidden_, *cos_, *sin_, *mask_, *output_;
    std::vector<std::pair<TensorBuffer*, TensorBuffer*>> cache_;
};

Row embedding(std::ifstream& table, int32_t token) {
    if (token < 0 || token >= static_cast<int32_t>(vocabularySize)) {
        throw std::runtime_error("Token outside embedding table");
    }
    std::array<_Float16,modelWidth> half{};
    table.seekg(static_cast<std::streamoff>(token) * sizeof(half));
    if (!table.read(reinterpret_cast<char*>(half.data()),sizeof(half))) {
        throw std::runtime_error("Cannot read embedding row");
    }
    Row row{};
    for (size_t i=0;i<row.size();++i) {
        row[i]=static_cast<float>(half[i]);
    }
    return row;
}

int32_t selectToken(qwen::QnnGraph& head, const Row& hidden, std::ifstream& table,
                    std::span<const float> norm, bool rerank) {
    const auto start = Clock::now();
    encode(hidden,named(head.inputs,"hidden"));
    const auto graphStart = Clock::now();
    head.execute();
    const auto graphMs = ms(graphStart);
    phase.headGraph += graphMs;
    auto& values=named(head.outputs,"tile_scores");
    auto& ids=named(head.outputs,"tile_positions");
    if (ids.data_type()!=QNN_DATATYPE_INT_32 || ids.elements()!=values.elements()) {
        throw std::runtime_error("Unexpected tile result");
    }
    std::vector<float> scores(values.elements());
    decode(values,scores);
    const auto* local=static_cast<const int32_t*>(ids.pointer());
    float meanSq=0;
    for (const auto value:hidden) {
        meanSq+=value*value/modelWidth;
    }
    const float inverse=1.0f/std::sqrt(meanSq+0.000001f);
    int32_t bestId=-1;
    float best=-std::numeric_limits<float>::infinity();
    for (size_t tile=0;tile<scores.size();++tile) {
        if (local[tile]<0 || local[tile]>=static_cast<int32_t>(tileSize)) {
            throw std::runtime_error("Invalid winner within tile");
        }
        const int32_t token=static_cast<int32_t>(tile*tileSize)+local[tile];
        float score=scores[tile];
        if (rerank) {
            auto row=embedding(table,token);
            score=0;
            if (headNeon) {
                for (size_t i=0;i<row.size();i+=4) {
                    const auto product=vmulq_f32(vld1q_f32(row.data()+i),vld1q_f32(hidden.data()+i));
                    const auto scaled=vmulq_f32(vmulq_n_f32(product,inverse),vld1q_f32(norm.data()+i));
                    score+=vgetq_lane_f32(scaled,0);
                    score+=vgetq_lane_f32(scaled,1);
                    score+=vgetq_lane_f32(scaled,2);
                    score+=vgetq_lane_f32(scaled,3);
                }
            } else {
            for (size_t i=0;i<row.size();++i) {
                score+=row[i]*hidden[i]*inverse*norm[i];
            }
            }
        }
        if (score>best) {
            best=score;
            bestId=token;
        }
    }
    phase.headHost += ms(start) - graphMs;
    return bestId;
}

#include "wave_prompt_context.hpp"

int main(int argc,char** argv) try {
    if (argc < 7) {
        throw std::runtime_error("Usage: full_htp_decoder runtime bundle max_tokens rerank prefill wav [wav ...]");
    }
    const std::filesystem::path bundle = argv[2];
    const char* variant = std::getenv("PV_QWEN_CONTEXTS");
    const std::filesystem::path contexts = variant ? std::filesystem::path(variant) : bundle;
    const size_t requested = std::stoul(argv[3]);
    const bool rerank = std::stoi(argv[4]) == 1;
    const bool batchPrefill = argc >= 6;
    const auto rope = readBinary<float>(bundle/"rope.raw");
    const auto norm = readBinary<float>(bundle/"norm.raw");
    std::ifstream embeddings(bundle/"embedding.fp16",std::ios::binary);
    if (!embeddings) {
        throw std::runtime_error("Cannot read embedding table");
    }
    qwen_radix::MelFeatures melMaker((bundle/"mel_filters.f32").c_str());
    qwen::QnnRuntime runtime(argv[1]);
    qwen::QnnRuntime::PerformanceVote vote(runtime,false);
    const auto audioInit=Clock::now();
    auto cnns=qwen::QnnGraph::load(runtime,(bundle/"audio_cnn.bin").string(),{"layer0_ar1"});
    auto windows=qwen::QnnGraph::load(runtime,(bundle/"audio_window.bin").string(),{"layer0_ar1"});
    std::cout << "encoder_init_ms," << ms(audioInit) << std::endl;
    const auto init = Clock::now();
    std::vector<Block> blocks;
    std::vector<Block> prefill;
    blocks.reserve(blockCount);
    if (batchPrefill) {
        prefill.reserve(blockCount);
    }
    const char* alternate = std::getenv("PV_AR1_ALTERNATE");
    const bool merged = alternate && std::getenv("PV_AR1_MERGED");
    for (size_t i=0;i<blockCount;++i) {
        const auto part="block-"+std::to_string(i);
        const auto shared=contexts/("shared-"+std::to_string(i)+".bin");
        if (alternate && (i == 0 || (merged && i == 1)) &&
            (!batchPrefill || !std::filesystem::is_regular_file(shared))) {
            throw std::runtime_error("Alternate AR1 requires the original AR64 graph: " + shared.string());
        }
        if (batchPrefill && std::filesystem::is_regular_file(shared)) {
            if (alternate && (i == 0 || (merged && i == 1))) {
                auto graphs=qwen::QnnGraph::load(runtime,shared.string(),{"decoder_ar64"},false,nullptr,"layer0_ar1");
                prefill.emplace_back(std::move(graphs[0]),bundle/part);
                if (i == 0) {
                    auto decode=qwen::QnnGraph::load(runtime,alternate,{"layer0_ar1"});
                    blocks.emplace_back(std::move(decode[0]),bundle/part,
                                        merged ? bundle/"block-1" : std::filesystem::path{});
                }
            } else {
                auto graphs=qwen::QnnGraph::load(runtime,shared.string(),{"layer0_ar1","decoder_ar64"});
                blocks.emplace_back(std::move(graphs[0]),bundle/part);
                prefill.emplace_back(std::move(graphs[1]),bundle/part);
            }
        } else {
            if (variant) {
                throw std::runtime_error("Missing selected context " + shared.string());
            }
            blocks.emplace_back(runtime,bundle/(part+".bin"),bundle/part,"layer0_ar1");
            if (batchPrefill) {
                prefill.emplace_back(runtime,bundle/("prefill-"+std::to_string(i)+".bin"),bundle/part,"decoder_ar64");
            }
        }
        std::cout << "loaded," << part << ',' << ms(init) << std::endl;
    }
    if (blocks.size() != blockCount - (merged ? 1 : 0)) {
        throw std::runtime_error("AR1 graph count mismatch");
    }
    const char* handoffMode = std::getenv("PV_AR1_HANDOFF");
    const bool directHandoff = handoffMode && std::string_view(handoffMode) == "1";
    if (directHandoff) {
        for (size_t i=1; i<blocks.size(); ++i) blocks[i-1].prepareHandoff(blocks[i]);
        std::cout << "ar1_handoff,lookup" << std::endl;
    }
    std::cout << "decode_graphs," << blocks.size() << std::endl;
    if (alternate) std::cout << "alternate_context," << alternate << std::endl;
    auto headGraphs=qwen::QnnGraph::load(runtime,(bundle/"head.bin").string(),{"layer0_ar1"});
    auto& head=*headGraphs.front();
    std::cout << "init_ms," << ms(init) << std::endl;

    auto forward=[&](Row hidden,size_t position) {
        std::array<float,capacity+1> mask{};
        std::fill(mask.begin()+position,mask.begin()+capacity,-10000.0f);
        std::span<const float> cos(rope.data()+position*2*headWidth,headWidth);
        std::span<const float> sin(rope.data()+position*2*headWidth+headWidth,headWidth);
        for (size_t i=0; i<blocks.size(); ++i) {
            Block* next = directHandoff && i+1<blocks.size() ? &blocks[i+1] : nullptr;
            phase.decodeBlocks[i] += blocks[i].run(
                hidden,cos,sin,mask,position,1,nullptr,0,directHandoff && i>0,next);
        }
        return hidden;
    };

    auto prefillBatch=[&](std::span<const Row> input,size_t captureFrom,std::vector<Row>* states) {
        Row output{};
        constexpr size_t width = 64;
        for (size_t pos=1;pos<input.size();pos+=width) {
            const size_t valid=std::min(width,input.size()-pos);
            std::vector<float> hiddenBlock(width*modelWidth);
            std::vector<float> cosBlock(width*headWidth),sinBlock(width*headWidth);
            std::vector<float> maskBlock(width*(capacity+width),-10000.0f);
            for (size_t row=0;row<width;++row) {
                if (row<valid) {
                    std::copy(input[pos+row].begin(),input[pos+row].end(),hiddenBlock.begin()+row*modelWidth);
                }
                const size_t ropePosition=std::min(pos+row,capacity-1);
                const auto* ropeRow=rope.data()+ropePosition*2*headWidth;
                std::copy_n(ropeRow,headWidth,cosBlock.begin()+row*headWidth);
                std::copy_n(ropeRow+headWidth,headWidth,sinBlock.begin()+row*headWidth);
                auto begin=maskBlock.begin()+row*(capacity+width);
                std::fill_n(begin,pos,0.0f);
                std::fill_n(begin+capacity,row+1,0.0f);
            }
            for (size_t i=0;i<prefill.size();++i) {
                phase.prefillBlocks[i] += prefill[i].run(
                    hiddenBlock,cosBlock,sinBlock,maskBlock,pos,valid,
                    &blocks[i-(merged && i>0 ? 1 : 0)],merged && i==1 ? 2*layersPerBlock : 0);
            }
            std::copy_n(hiddenBlock.begin()+(valid-1)*modelWidth,modelWidth,output.begin());
            if (states) {
                for (size_t row=0;row<valid;++row) {
                    if (pos+row>=captureFrom) {
                        std::copy_n(hiddenBlock.begin()+row*modelWidth,modelWidth,states->emplace_back().begin());
                    }
                }
            }
        }
        return output;
    };

    auto epochMs=[] {
        return std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()).count();
    };
    const char* pauseText=std::getenv("PV_BENCH_PAUSE_MS");
    const auto pause=std::chrono::milliseconds(pauseText ? std::clamp(std::stoi(pauseText),0,2000) : 850);
    std::cout << "ready_epoch_ms," << epochMs() << std::endl;
    // Legacy verification wins when explicitly requested, keeping its original behavior.
    const bool legacyVerify = std::getenv("PV_QWEN_VERIFY_ZH") != nullptr;
    const char* s0Text = legacyVerify ? nullptr : std::getenv("PV_QWEN_S0_PREFIX");
    constexpr std::array<int32_t,2> eosTokens{151643,151645};
    const auto s0 = qwen::parseFixedPrefix(s0Text,vocabularySize,eosTokens);
    for (int clip=6;clip<argc;++clip) {
        const auto wall=Clock::now();
        phase = {};
        std::cout << "wav," << std::filesystem::path(argv[clip]).filename().string() << std::endl;
        const auto resetBegin = Clock::now();
        for (auto& block:blocks) block.reset();
        for (auto& block:prefill) block.reset();
        std::cout << "kv_reset_ms," << ms(resetBegin) << std::endl;
        const auto prompt = wavePrompt(*cnns.front(),*windows.front(),melMaker,bundle,argv[clip],embeddings);
        if (prompt.size()<2 || prompt.size()>=capacity || !requested ||
            rope.size()!=capacity*2*headWidth || norm.size()!=modelWidth) {
            throw std::runtime_error("Invalid prompt, capacity or assets");
        }
        const size_t maxNew = std::min(requested,capacity-prompt.size());
        std::cout << "prompt_rows," << prompt.size() << std::endl;
        constexpr std::array<int32_t,3> legacyGuess{11528,8453,151704};
        const std::span<const int32_t> guess = s0Text
            ? std::span<const int32_t>(s0.tokens.data(),s0.size)
            : std::span<const int32_t>(legacyGuess);
        const bool verifyPrefix = (s0Text ? !guess.empty() : legacyVerify) &&
                                  !std::getenv("PV_QWEN_SUFFIX") &&
                                  batchPrefill && maxNew > guess.size();
        const auto begin=Clock::now();
        Row hidden{};
        size_t accepted=0;
        auto tryPrefix = [&] {
            std::vector<Row> expanded(prompt);
            for (const auto token:guess) {
                expanded.push_back(embedding(embeddings,token));
            }
            std::vector<Row> states;
            hidden=prefillBatch(expanded,prompt.size()-1,&states);
            if (states.size()!=guess.size()+1) {
                throw std::runtime_error("Missing verification states");
            }
            for (size_t i=0;i<guess.size();++i) {
                if (selectToken(head,states[i],embeddings,norm,rerank)!=guess[i]) return false;
            }
            return true;
        };
        const char* s0Status = !s0.size ? "invalid" : "unavailable";
        if (verifyPrefix) {
            if (s0Text) {
                try {
                    accepted = tryPrefix() ? guess.size() : 0;
                    s0Status = accepted ? "match" : "mismatch";
                } catch (const std::exception&) {
                    // A failed seek/read can leave failbit set before ordinary AR1 retries.
                    embeddings.clear();
                    s0Status = "error";
                }
            } else {
                accepted = tryPrefix() ? guess.size() : 0;
            }
            if (!accepted) {
                // A rejected draft can have written KV rows. Rebuild from the original prompt.
                for (auto& block:blocks) block.reset();
                for (auto& block:prefill) block.reset();
                hidden=prefillBatch(prompt,0,nullptr);
            }
        } else if (batchPrefill) {
            hidden=prefillBatch(prompt,0,nullptr);
        } else {
            for (size_t pos=1;pos<prompt.size();++pos) {
                hidden=forward(prompt[pos],pos);
            }
        }
        if (s0Text) std::cout << "s0_prefix," << s0Status << std::endl;
        std::cout << "prefix_verified," << accepted << std::endl;
        std::cout << "prefill_ms," << ms(begin) << std::endl;
        if (accepted) std::cout << "first_token_wall_ms," << ms(wall) << std::endl;
        for (size_t i=0;i<accepted;++i) {
            std::cout << "token," << i << ',' << guess[i] << ",0" << std::endl;
        }
        int32_t token = -1;
        for (size_t i = accepted; i < maxNew; ++i) {
            const auto step = Clock::now();
            if (i > accepted) {
                if (i==accepted+1) vote.decodePolling(true);
                hidden = forward(embedding(embeddings,token),prompt.size()+i-1);
            }
            token = selectToken(head,hidden,embeddings,norm,rerank);
            if (!i) std::cout << "first_token_wall_ms," << ms(wall) << std::endl;
            std::cout << "token," << i << ',' << token << ',' << ms(step) << std::endl;
            if (token == 151643 || token == 151645) {
                break;
            }
        }
        vote.decodePolling(false);
        std::cout << "inference_ms," << ms(begin) << std::endl;
        std::cout << "stop," << ((token==151643 || token==151645) ? "eos" : "limit") << std::endl;
        if (token!=151643 && token!=151645) {
            std::cout << "limit_reason," << (maxNew<requested ? "context_capacity" : "max_new") << std::endl;
        }
        std::cout << "profile," << phase.prefillGraph << ',' << phase.decodeGraph << ','
                  << phase.blockHost << ',' << phase.headGraph << ',' << phase.headHost << '\n';
        if (profileBlocks) {
            for (size_t i=0; i<prefill.size(); ++i) {
                std::cout << "block_profile,prefill," << i << ',' << phase.prefillBlocks[i] << '\n';
            }
            for (size_t i=0; i<blocks.size(); ++i) {
                std::cout << "block_profile,decode," << i << ',' << phase.decodeBlocks[i] << '\n';
            }
        }
        std::cout << "warm_wall_ms," << ms(wall) << std::endl;
        if (clip+1<argc) std::this_thread::sleep_for(pause);
    }
    std::cout << "done_epoch_ms," << epochMs() << std::endl;
    return 0;
} catch (const qwen::QnnError& error) {
    std::cerr << error.operation << ": " << error.status << '\n';
    return 1;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
