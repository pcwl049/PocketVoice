"""Generate a continuous four-native-block Qwen AR2 verification experiment."""
import argparse
from pathlib import Path

from generate_qwen_native_swap import replace_once


def generate(source):
    source = replace_once(source, "constexpr size_t oracleWidth = 4;", "constexpr size_t oracleWidth = 2;")
    source = source.replace("decoder_ar4", "decoder_ar2").replace("head_ar4", "head_ar2").replace("AR4", "AR2")
    start = source.index("    void snapshotPrefixFrom(")
    end = source.index("    uint64_t prefixHash(", start)
    snapshot = source[start:end]
    snapshot = replace_once(snapshot, "KvCopyStats& stats)", "KvCopyStats& stats, size_t previousPosition=0)")
    snapshot = replace_once(snapshot, "if (!position || position > capacity)",
                            "if (!position || position > capacity || previousPosition > position)")
    snapshot = replace_once(snapshot, "            const size_t count = position * headWidth;",
                            "            const size_t begin = previousPosition * headWidth;\n"
                            "            const size_t count = position * headWidth;")
    snapshot = replace_once(snapshot, "std::copy_n(src + base,count,dst + base)",
                            "std::copy_n(src + base + begin,count-begin,dst + base + begin)")
    snapshot = replace_once(snapshot, "requantizeFast(src + base,dst + base,count,from,to)",
                            "requantizeFast(src + base + begin,dst + base + begin,count-begin,from,to)")
    snapshot = snapshot.replace("size_t j = 0; j < count", "size_t j = begin; j < count")
    snapshot = replace_once(snapshot, "                std::fill_n(dst + base + count,(capacity - position) * headWidth,zero);",
                            "                if (!previousPosition)\n"
                            "                    std::fill_n(dst + base + count,(capacity - position) * headWidth,zero);")
    source = source[:start] + snapshot + source[end:]
    start = source.index("    void clearRows(")
    end = source.index("    void commitTo(", start)
    source = source[:start] + r'''    std::vector<uint16_t> saveRows(size_t position, size_t rows) const {
        std::vector<uint16_t> saved;
        const auto count=rows*headWidth;
        saved.reserve(cache_.size()*heads*count);
        for (const auto& entry : cache_) {
            const auto* data=static_cast<const uint16_t*>(entry.first->pointer());
            for (size_t head=0; head<heads; ++head) {
                const auto* row=data+(head*capacity+position)*headWidth;
                saved.insert(saved.end(),row,row+count);
            }
        }
        return saved;
    }

    void restoreSuffix(size_t position, size_t rows, size_t accepted, std::span<const uint16_t> saved) {
        const auto skip=accepted*headWidth;
        const auto count=rows*headWidth;
        for (const auto& entry : cache_) {
            auto* data=static_cast<uint16_t*>(entry.first->pointer());
            for (size_t head=0; head<heads; ++head) {
                std::copy_n(saved.begin()+skip,count-skip,data+(head*capacity+position)*headWidth+skip);
                saved=saved.subspan(count);
            }
        }
    }

    uint64_t replayOutputFingerprint() const {
        uint64_t digest=14695981039346656037ull;
        const auto mix=[&](const TensorBuffer& tensor) {
            const auto* codes=static_cast<const uint16_t*>(tensor.pointer());
            for (size_t i=0;i<tensor.elements();++i) {
                digest^=codes[i];
                digest*=1099511628211ull;
            }
        };
        mix(*output_);
        for (const auto& entry : cache_) mix(*entry.second);
        return digest;
    }

    size_t checkOutside(std::span<const uint16_t> before,size_t position,size_t rows) const {
        const auto after=saveRows(0,capacity);
        size_t checked=0;
        for (size_t base=0; base<after.size(); base+=capacity*headWidth) {
            const auto begin=base+position*headWidth;
            const auto end=begin+rows*headWidth;
            const auto last=base+capacity*headWidth;
            if (!std::equal(before.begin()+base,before.begin()+begin,after.begin()+base) ||
                !std::equal(before.begin()+end,before.begin()+last,after.begin()+end))
                throw std::runtime_error("Unexpected KV write outside committed rows");
            checked+=begin-base+last-end;
        }
        return checked;
    }

''' + source[end:]
    start = source.index("        const size_t nativePrefix = ")
    end = source.index("        vote.decodePolling(true);", start)
    source = source[:start] + r'''        constexpr size_t nativePrefix = 4;
        const auto hybridStart = Clock::now();
        size_t total=1, mismatches=0, rejected=0, targetDrifts=0;
        const char* rejectText=std::getenv("PV_QWEN06_REJECT_INDEX");
        const char* tokenText=std::getenv("PV_QWEN06_REJECT_TOKEN");
        if (bool(rejectText)!=bool(tokenText)) throw std::runtime_error("Incomplete injection");
        const size_t rejectIndex=rejectText?std::stoul(rejectText):gold.size();
        const auto wrong=tokenText?std::stoul(tokenText):0;
        if (rejectText && (rejectIndex==0 || rejectIndex>=gold.size() || wrong>=vocabularySize ||
                           wrong==static_cast<size_t>(gold[rejectIndex])))
            throw std::runtime_error("Invalid wrong-candidate injection");
        bool injected=false;
        size_t nativeTailCount=std::getenv("PV_QWEN06_CANONICAL_TAIL") ? 3 : 0;
        if (const char* text=std::getenv("PV_QWEN06_CANONICAL_TAIL_COUNT")) {
            if (text[0]<'0' || text[0]>'3' || text[1]!='\0')
                throw std::runtime_error("Expected zero to three native tail blocks");
            nativeTailCount=static_cast<size_t>(text[0]-'0');
        }
        const auto nativeTailEnd=nativePrefix+nativeTailCount;
        const bool replayHandoff=nativeTailCount>1 && std::getenv("PV_QWEN06_REPLAY_HANDOFF");
        const bool auditReplay=std::getenv("PV_QWEN06_AUDIT_REPLAY")!=nullptr;
        if (replayHandoff) for (size_t b=nativePrefix;b+1<nativeTailEnd;++b) {
            blocks[b].prepareHandoff(blocks[b+1]);
        }
        std::cout<<"hybrid_replay_handoff,"<<replayHandoff<<'\n';
        const bool incrementalKv=std::getenv("PV_QWEN06_INCREMENTAL_KV")!=nullptr;
        const bool auditMirror=incrementalKv && std::getenv("PV_QWEN06_AUDIT_MIRROR")!=nullptr;
        const bool profileStages=std::getenv("PV_QWEN06_PROFILE_STAGES")!=nullptr;
        size_t mirrorPosition=0;
        std::cout<<"hybrid_kv_sync_policy,"<<(incrementalKv?"incremental":"full")<<'\n';
        std::cout<<"hybrid_kv_policy,"<<(nativeTailCount==0 ? "batch-tail" :
                                        nativeTailCount==3 ? "native-tail" : "partial-tail")<<'\n';
        std::cout<<"hybrid_tail_native_blocks,"<<nativeTailCount<<'\n';
        std::cout<<"hybrid_first,"<<token<<'\n';
''' + source[end:]
    source = replace_once(source, '''            if(rejectLane<rows && (!rejected || everyRound)) {
                proposed[rejectLane]=gold[total+rejectLane]==13 ? 11 : 13;
            }''', r'''            const bool inject=rejectIndex>=total && rejectIndex-total<rows;
            if (inject) {
                proposed[rejectIndex-total]=static_cast<int32_t>(wrong);
                injected=true;
                std::cout<<"hybrid_injected,"<<rejectIndex<<','<<wrong<<'\n';
            }
            const bool audit=inject && std::getenv("PV_QWEN06_FULL_KV_AUDIT")!=nullptr;
            std::array<std::vector<uint16_t>,blockCount> full;
            if (audit) for (size_t b=0;b<blocks.size();++b) full[b]=blocks[b].saveRows(0,capacity);
            std::array<std::vector<uint16_t>,nativePrefix> backup;
            for (size_t b=0;b<nativePrefix;++b) backup[b]=blocks[b].saveRows(pos,rows);''')
    source = replace_once(source, "            const double nativeMs=ms(roundStart);", r'''            const double nativeMs=ms(roundStart);
            std::array<float,oracleWidth*modelWidth> nativeTailInput;
            if (nativeTailCount) nativeTailInput=packed;''')
    source = replace_once(source, '''            KvCopyStats stats;
            for(size_t b=nativePrefix;b<blocks.size();++b) {
                oracle[b].snapshotPrefixFrom(blocks[b],pos,stats);
                oracle[b].run(packed,cos,sin,mask,pos,rows,nullptr,0,false,nullptr,false);
            }
            const double tailMs=ms(roundStart)-nativeMs;''', r'''            KvCopyStats stats;
            double mirrorMs=0;
            size_t auditedCodes=0;
            const size_t previous=incrementalKv?mirrorPosition:0;
            for(size_t b=nativePrefix;b<blocks.size();++b) {
                const auto mirrorStart=profileStages?Clock::now():Clock::time_point{};
                oracle[b].snapshotPrefixFrom(blocks[b],pos,stats,previous);
                if (profileStages) mirrorMs+=ms(mirrorStart);
                if (auditMirror) {
                    const auto incremental=oracle[b].saveRows(0,capacity);
                    KvCopyStats control;
                    oracle[b].snapshotPrefixFrom(blocks[b],pos,control);
                    if (incremental!=oracle[b].saveRows(0,capacity))
                        throw std::runtime_error("Incremental KV differs from full snapshot");
                    auditedCodes+=incremental.size();
                }
                oracle[b].run(packed,cos,sin,mask,pos,rows,nullptr,0,false,nullptr,false);
            }
            mirrorPosition=pos;
            const double tailMs=ms(roundStart)-nativeMs;
            std::cout<<"hybrid_kv_sync,"<<total<<','<<previous<<','<<pos<<','
                     <<(pos-previous)*(blocks.size()-nativePrefix)*oraclePairs*heads*headWidth
                     <<','<<auditedCodes<<'\n';''')
    source = replace_once(source, '''            encode(packed,named(oracleHead.inputs,"hidden"));
            oracleHead.execute();''', '''            const auto encodeStart=profileStages?Clock::now():Clock::time_point{};
            encode(packed,named(oracleHead.inputs,"hidden"));
            const auto graphStart=profileStages?Clock::now():Clock::time_point{};
            oracleHead.execute();
            const double graphMs=profileStages?ms(graphStart):0;
            const double encodeMs=profileStages
                ? std::chrono::duration<double,std::milli>(graphStart-encodeStart).count() : 0;''')
    start = source.index("            size_t accepted=0, corrected=0;")
    end = source.index("            if (mismatches) break;", start)
    source = source[:start] + r'''            double headMs=0;
            size_t accepted=0, corrected=0;
            bool rejection=false;
            for(size_t lane=0;lane<rows;++lane) {
                Row state{};
                std::copy_n(packed.data()+lane*modelWidth,modelWidth,state.begin());
                const auto headStart=profileStages?Clock::now():Clock::time_point{};
                const auto next=selectHeadRow(oracleHead,state,embeddings,norm,rerank,lane,oracleWidth);
                if (profileStages) headMs+=ms(headStart);
                if (next<0) throw std::runtime_error("Missing verifier target");
                std::cout<<"hybrid_candidate,"<<total+lane<<','<<proposed[lane]<<','<<next<<','<<gold[total+lane]<<'\n';
                targetDrifts+=next!=gold[total+lane];
                if (next!=proposed[lane]) {
                    rejection=true;
                    break;
                }
                token=next;
                std::cout<<"hybrid_token,"<<total+lane<<','<<gold[total+lane]<<','<<token<<'\n';
                ++accepted;
                mismatches+=token!=gold[total+lane];
                if (isEos(token) || mismatches) break;
            }
            if (accepted<rows) for (size_t b=0;b<nativePrefix;++b) {
                blocks[b].restoreSuffix(pos,rows,accepted,backup[b]);
            }
            const auto replayStart=profileStages?Clock::now():Clock::time_point{};
            if (nativeTailCount) {
                for (size_t lane=0;lane<accepted;++lane) {
                    const auto slot=pos+lane;
                    std::array<float,capacity+1> singleMask{};
                    std::fill(singleMask.begin()+slot,singleMask.begin()+capacity,-10000.f);
                    auto row=std::span<float>(nativeTailInput).subspan(lane*modelWidth,modelWidth);
                    for (size_t b=nativePrefix;b<nativeTailEnd;++b) {
                        auto* next=replayHandoff && b+1<nativeTailEnd ? &blocks[b+1] : nullptr;
                        blocks[b].run(row,std::span<const float>(cos).subspan(lane*headWidth,headWidth),
                                      std::span<const float>(sin).subspan(lane*headWidth,headWidth),
                                      singleMask,slot,1,nullptr,0,replayHandoff && b>nativePrefix,next);
                        if (auditReplay) {
                            std::cout<<"hybrid_replay_output,"<<slot<<','<<b<<','
                                     <<blocks[b].replayOutputFingerprint()<<'\n';
                        }
                    }
                }
            }
            const double replayMs=profileStages?ms(replayStart):0;
            if (accepted) {
                for (size_t b=nativeTailEnd;b<blocks.size();++b) oracle[b].commitTo(blocks[b],pos,accepted);
            }
            size_t preCheck=0, postCheck=0;
            if (audit) for (size_t b=0;b<blocks.size();++b) preCheck+=blocks[b].checkOutside(full[b],pos,accepted);
            if (rejection) {
                ++rejected;
                const Row state=forward(embedding(embeddings,token),pos+accepted);
                token=selectToken(head,state,embeddings,norm,rerank);
                std::cout<<"hybrid_correction,"<<total+accepted<<','<<gold[total+accepted]<<','<<token<<'\n';
                mismatches+=token!=gold[total+accepted];
                corrected=1;
            }
            if (audit) {
                for (size_t b=0;b<blocks.size();++b) postCheck+=blocks[b].checkOutside(full[b],pos,accepted+corrected);
                std::cout<<"hybrid_protected,"<<total<<','<<preCheck<<','<<postCheck<<'\n';
            }
            total += accepted+corrected;
            std::cout<<"hybrid_round,"<<pos<<','<<rows<<','<<accepted<<','<<nativeMs<<','
                     <<tailMs<<','<<ms(roundStart)<<','<<corrected<<'\n';
            if (profileStages) {
                std::cout<<"hybrid_profile,"<<pos<<','<<mirrorMs<<','<<headMs<<','<<replayMs<<'\n';
                std::cout<<"hybrid_head_call,"<<pos<<','<<encodeMs<<','<<graphMs<<'\n';
            }
''' + source[end:]
    source = replace_once(source, r'''                 <<ms(hybridStart)<<','<<rejected<<'\n';''',
                          r'''                 <<ms(hybridStart)<<','<<rejected<<','<<targetDrifts<<','<<injected<<'\n';''')
    return source


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path, help="archived oracle-ar4-hybrid-reject.cc")
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    args.output.write_text(generate(args.source.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    main()
