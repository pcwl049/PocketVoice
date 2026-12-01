#pragma once
#include "qwen_mel_radix.hpp"

std::vector<float> readPcm16(const std::filesystem::path& path) {
    auto data=readBinary<unsigned char>(path);
    auto at32=[&](size_t offset) {
        return static_cast<uint32_t>(data[offset]) |
            (static_cast<uint32_t>(data[offset+1])<<8) |
            (static_cast<uint32_t>(data[offset+2])<<16) |
            (static_cast<uint32_t>(data[offset+3])<<24);
    };
    auto at16=[&](size_t offset) {
        return static_cast<uint16_t>(data[offset]|(static_cast<uint16_t>(data[offset+1])<<8));
    };
    if (data.size()<12 || std::memcmp(data.data(),"RIFF",4) ||
        std::memcmp(data.data()+8,"WAVE",4)) {
        throw std::runtime_error("Invalid WAV file");
    }
    bool format=false;
    for (size_t pos=12; pos+8<=data.size();) {
        const size_t n=at32(pos+4);
        const size_t payload=pos+8;
        if (n>data.size()-payload) {
            throw std::runtime_error("WAV chunk exceeds file");
        }
        if (!std::memcmp(data.data()+pos,"fmt ",4) && n>=16) {
            format=(at16(payload)==1 && at16(payload+2)==1 && at32(payload+4)==16000 &&
                    at16(payload+14)==16);
        } else if (!std::memcmp(data.data()+pos,"data",4)) {
            if (!format || n%2 || !n || n>16000*24*2) {
                throw std::runtime_error("Expected 16 kHz mono PCM16 WAV up to 24 seconds");
            }
            std::vector<float> samples(n/2);
            for (size_t i=0;i<samples.size();++i) {
                samples[i]=static_cast<int16_t>(at16(payload+i*2))/32768.0f;
            }
            return samples;
        }
        pos=payload+n+(n&1);
    }
    throw std::runtime_error("WAV has no audio");
}

std::vector<Row> wavePrompt(qwen::QnnGraph& cnn, qwen::QnnGraph& window, const qwen_radix::MelFeatures& melMaker, const std::filesystem::path& bundle,
                            const std::filesystem::path& path, EmbeddingTable& embeddings) {
    const auto startMel=Clock::now();
    const auto samples=readPcm16(path);

    size_t frames=0;
    const auto mel=melMaker.compute(samples.data(),samples.size(),frames);
    std::cout << "mel_ms," << ms(startMel) << std::endl;
    const auto startEncoder=Clock::now();
    std::vector<float> packed;

    for (size_t start=0; start<frames; start+=100) {
        std::array<float,128*100> features{};
        for (size_t m=0;m<128;++m) {
            for (size_t row=0;row<100;++row) {
                features[m*100+row]=mel[(start+row)*128+m];
            }
        }
        encode(features,named(cnn.inputs,"mel"));
        cnn.execute();
        if (profileRequests) ++phase.cnnCalls;
        std::array<float,13*1024> output{};
        decode(named(cnn.outputs,"audio_hidden"),output);
        const size_t tokens=(std::min<size_t>(100,frames-start)+7)/8;
        packed.insert(packed.end(),output.begin(),output.begin()+tokens*1024);
    }

    const size_t audioTokens=packed.size()/1024;
    std::vector<Row> result;
    const char* prefixFile = std::getenv("PV_QWEN_PREFIX");
    const auto prefix=readBinary<int32_t>(prefixFile ? std::filesystem::path(prefixFile) : bundle/"prefix.i32");
    const char* suffixFile = std::getenv("PV_QWEN_SUFFIX");
    const auto suffix=readBinary<int32_t>(suffixFile ? std::filesystem::path(suffixFile) : bundle/"suffix.i32");
    result.reserve(prefix.size()+audioTokens+suffix.size());
    for (const auto id:prefix) {
        result.push_back(embedding(embeddings,id));
    }
    for (size_t from=0;from<audioTokens;from+=104) {
        const size_t count=std::min<size_t>(104,audioTokens-from);
        std::vector<float> audio(104*1024);
        std::array<float,104> mask{};
        std::copy_n(packed.data()+from*1024,count*1024,audio.data());
        std::fill(mask.begin()+count,mask.end(),-10000.0f);
        encode(audio,named(window.inputs,"hidden"));
        encode(mask,named(window.inputs,"key_mask"));
        window.execute();
        if (profileRequests) ++phase.encoderCalls;
        std::vector<float> vectors(104*modelWidth);
        decode(named(window.outputs,"audio_hidden"),vectors);
        for (size_t i=0;i<count;++i) {
            auto& row=result.emplace_back();
            std::copy_n(vectors.data()+i*modelWidth,modelWidth,row.begin());
        }
    }
    for (const auto id:suffix) {
        result.push_back(embedding(embeddings,id));
    }
    std::cout << "encoder_ms," << ms(startEncoder) << std::endl;
    return result;
}
