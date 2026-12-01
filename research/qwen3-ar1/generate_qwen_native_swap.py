"""Replay Qwen verifier mismatches with subsets of native AR1 Decoder blocks."""
import argparse
from pathlib import Path


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"Unexpected archived source near {old[:70]}")
    return text.replace(old, new, 1)


def use_row_rollback(code):
    start = code.index("    std::pair<double,size_t> replayNativeWindow")
    end = code.index("    uint64_t prefixHash", start)
    method = code[start:end]
    method = replace_once(method, "        const auto before=historyCodes();", r'''        if (!valid || position>capacity || valid>capacity-position)
            throw std::runtime_error("Invalid native KV write window");
        const auto rowCodes=valid*headWidth;
        std::vector<uint16_t> snapshot(cache_.size()*heads*rowCodes);
        const auto visit=[&](auto transfer) {
            auto* saved=snapshot.data();
            for (const auto& entry : cache_) {
                auto* data=static_cast<uint16_t*>(entry.first->pointer());
                for (size_t head=0; head<heads; ++head) {
                    transfer(data+(head*capacity+position)*headWidth,saved);
                    saved+=rowCodes;
                }
            }
        };
        visit([&](const auto* source,auto* saved) { std::copy_n(source,rowCodes,saved); });
        const auto restore=[&] {
            visit([&](auto* destination,const auto* saved) { std::copy_n(saved,rowCodes,destination); });
        };
        const bool audit=std::getenv("PV_QWEN06_FULL_KV_AUDIT")!=nullptr;
        const auto before=audit ? historyCodes() : std::vector<uint16_t>{};''')
    if method.count("restoreHistory(before);") != 2:
        raise ValueError("Unexpected native replay restore sites")
    method = method.replace("restoreHistory(before);", "restore();")
    method = replace_once(method, "if (historyCodes()!=before)", "if (audit && historyCodes()!=before)")
    method = replace_once(method, "return {graphMs,before.size()};",
                          "return {graphMs,audit ? before.size() : snapshot.size()};")
    return code[:start] + method + code[end:]


def generate(code, fixed_mask=None, row_rollback=False):
    marker = "    uint64_t prefixHash(size_t position) const {"
    code = replace_once(code, marker, r'''    std::vector<uint16_t> historyCodes() const {
        std::vector<uint16_t> codes;
        for (const auto& entry : cache_) {
            const auto& history=*entry.first;
            const auto* first=static_cast<const uint16_t*>(history.pointer());
            codes.insert(codes.end(),first,first+history.elements());
        }
        return codes;
    }

    void restoreHistory(std::span<const uint16_t> snapshot) {
        for (const auto& entry : cache_) {
            auto& history=*entry.first;
            const auto count=history.elements();
            if (snapshot.size()<count) throw std::runtime_error("Incomplete native KV snapshot");
            std::copy_n(snapshot.begin(),count,static_cast<uint16_t*>(history.pointer()));
            snapshot=snapshot.subspan(count);
        }
        if (!snapshot.empty()) throw std::runtime_error("Oversize native KV snapshot");
    }

    std::pair<double,size_t> replayNativeWindow(std::span<float> hidden, std::span<const float> cos,
                                                   std::span<const float> sin, size_t position, size_t valid) {
        const auto before=historyCodes();
        double graphMs=0;
        try {
            for (size_t row=0; row<valid; ++row) {
                const auto slot=position+row;
                std::array<float,capacity+1> nativeMask{};
                std::fill(nativeMask.begin()+slot,nativeMask.begin()+capacity,-10000.f);
                graphMs+=run(hidden.subspan(row*modelWidth,modelWidth),cos.subspan(row*headWidth,headWidth),
                             sin.subspan(row*headWidth,headWidth),nativeMask,slot);
            }
        } catch (...) {
            restoreHistory(before);
            throw;
        }
        restoreHistory(before);
        if (historyCodes()!=before) throw std::runtime_error("Native KV restoration changed codes");
        return {graphMs,before.size()};
    }

''' + marker)
    if row_rollback:
        code = use_row_rollback(code)
    if fixed_mask is not None:
        entry = """        for (auto& block : oracle)
            decoderMs += block.run(hidden,cos,sin,mask,position,valid,nullptr,0,false,nullptr,false);
"""
        return replace_once(code, entry, r'''        constexpr unsigned fixedMask=MASK_TO_REPLAY;
        size_t checkedCodes=0;
        for (size_t b=0; b<oracle.size(); ++b) {
            if (fixedMask & (1u<<b)) {
                const auto [nativeMs,checked]=blocks[b].replayNativeWindow(hidden,cos,sin,position,valid);
                checkedCodes+=checked;
                decoderMs+=nativeMs;
            } else {
                decoderMs+=oracle[b].run(hidden,cos,sin,mask,position,valid,nullptr,0,false,nullptr,false);
            }
        }
        std::cout<<"fixed_swap,"<<first<<','<<fixedMask<<','<<checkedCodes<<'\n';
'''.replace("MASK_TO_REPLAY", str(fixed_mask)))
    marker = "        const auto saved = phase;\n        double decoderMs = 0;"
    code = replace_once(code, marker, "        const auto windowInput=hidden;\n" + marker)
    marker = "        crossFirst=first;"
    code = replace_once(code, marker, r'''        if (exact!=valid) {
            // The original window has not executed any of its native rows yet.
            const auto lane=acceptedPrefix;
            const auto wrong=predictions[lane];
            auto injected=windowInput;
            if (lane+1<valid) {
                const auto afterWrong=embedding(embeddings,wrong);
                std::copy(afterWrong.begin(),afterWrong.end(),injected.begin()+(lane+1)*modelWidth);
            }
            const auto replay=[&](unsigned maskOfNative, auto inputRows) {
                size_t restored=0;
                for (size_t b=0; b<oracle.size(); ++b) {
                    if (!(maskOfNative & (1u<<b))) {
                        oracle[b].run(inputRows,cos,sin,mask,position,valid,nullptr,0,false,nullptr,false);
                        continue;
                    }
                    restored+=blocks[b].replayNativeWindow(inputRows,cos,sin,position,valid).second;
                }
                encode(inputRows,named(oracleHead.inputs,"hidden"));
                oracleHead.execute();
                std::array<int32_t,oracleWidth> ids{};
                for (size_t row=0; row<valid; ++row) {
                    Row hiddenRow{};
                    std::copy_n(inputRows.begin()+row*modelWidth,modelWidth,hiddenRow.begin());
                    ids[row]=selectHeadRow(oracleHead,hiddenRow,embeddings,norm,rerank,row,oracleWidth);
                }
                return std::make_tuple(ids,inputRows,restored);
            };
            const auto [controlIds,controlHidden,controlKv]=replay(0,windowInput);
            if (controlIds!=predictions || controlHidden!=hidden || controlKv)
                throw std::runtime_error("Same-state control changed before the swap");
            for (unsigned subset : {0,1,2,4,8,16,32,64,3,7,15,31,63,96,112,127}) {
                const auto [ids,armHidden,checked]=replay(subset,windowInput);
                const auto [test,injectedHidden,checkedInjected]=replay(subset,injected);
                if (!std::equal(ids.begin(),ids.begin()+lane+1,test.begin()) || checked!=checkedInjected)
                    throw std::runtime_error("Wrong candidate changed an upstream decision");
                size_t keep=0;
                while (keep<=lane && test[keep]==(keep==lane?wrong:gold[first+keep])) ++keep;
                if (subset==127 && !std::equal(ids.begin(),ids.begin()+valid,gold.begin()+first))
                    throw std::runtime_error("All-native window differs from the frozen tape");
                std::cout<<"swap_arm,"<<first<<','<<position<<','<<valid<<','<<lane<<','<<subset
                         <<','<<gold[first+lane]<<','<<wrong<<','<<ids[lane]<<','<<keep
                         <<','<<checked<<','<<checkedInjected<<'\n';
                for (size_t row=0; row<valid; ++row) {
                    std::cout<<"swap_token,"<<first<<','<<subset<<','<<row<<','
                             <<gold[first+row]<<','<<ids[row]<<'\n';
                }
            }
            const auto [restoredIds,restoredHidden,restoredKv]=replay(0,windowInput);
            if (restoredIds!=controlIds || restoredHidden!=controlHidden || restoredKv)
                throw std::runtime_error("Same-state control changed after the swap");
            phase=saved;
            std::cout<<"swap_restore,"<<first<<','<<position<<','<<valid<<'\n';
        }
''' + marker)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="generated same-hidden Head crossover source")
    parser.add_argument("output", type=Path)
    parser.add_argument("--fixed-mask", type=int, help="apply one subset to every candidate window")
    parser.add_argument("--row-rollback", action="store_true", help="save only this window's writable KV slots")
    args = parser.parse_args()
    if args.fixed_mask is not None and not 0 <= args.fixed_mask < 128:
        parser.error("fixed mask must select only the seven Decoder blocks")
    if args.row_rollback and args.fixed_mask is None:
        parser.error("--row-rollback requires --fixed-mask")
    source = args.source.read_text(encoding="utf-8")
    args.output.write_text(generate(source, args.fixed_mask, args.row_rollback), encoding="utf-8")


if __name__ == "__main__":
    main()
