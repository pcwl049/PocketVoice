"""Replay Qwen verifier mismatches with subsets of native AR1 Decoder blocks."""
import argparse
from pathlib import Path


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"Unexpected archived source near {old[:70]}")
    return text.replace(old, new, 1)


def generate(code):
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

''' + marker)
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
                    auto& native=blocks[b];
                    const auto before=native.historyCodes();
                    try {
                        for (size_t row=0; row<valid; ++row) {
                            const auto slot=position+row;
                            std::array<float,capacity+1> nativeMask{};
                            std::fill(nativeMask.begin()+slot,nativeMask.begin()+capacity,-10000.f);
                            native.run(std::span<float>(inputRows).subspan(row*modelWidth,modelWidth),
                                std::span<const float>(cos).subspan(row*headWidth,headWidth),
                                std::span<const float>(sin).subspan(row*headWidth,headWidth),nativeMask,slot);
                        }
                    } catch (...) {
                        native.restoreHistory(before);
                        throw;
                    }
                    native.restoreHistory(before);
                    if (native.historyCodes()!=before) throw std::runtime_error("Native KV restoration changed codes");
                    restored+=before.size();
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
    args = parser.parse_args()
    args.output.write_text(generate(args.source.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    main()
