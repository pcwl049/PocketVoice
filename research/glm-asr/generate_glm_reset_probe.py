"""Extend the archived shared GLM rejection probe to replay requests in one process."""
import argparse
from pathlib import Path
import re


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Unexpected shared-probe source around {old[:90]}")
    return source.replace(old, new, 1)


def generate(source):
    # Rebind archived absolute includes to the current checkout via -I.
    source, includes = re.subn(r'#include "[^"\n]*/(glm_ar1\.cc|greedy_verification\.hpp)"', r'#include "\1"', source)
    if includes != 2:
        raise ValueError("Expected both runner includes")
    args_start = source.index("    requireOracle(argc==9")
    args_end = source.index("    const auto rope=", args_start)
    source = source[:args_start] + r'''    requireOracle(argc==5,"usage: probe RUNTIME AR1_BUNDLE SHARED_CONTEXTS REQUEST_LIST");
    const Path root=argv[2];
    std::ifstream requests(argv[4]);
    requireOracle(bool(requests),"Cannot read request list");
''' + source[args_end:]
    audio_start = source.index("    std::vector<float> audio;")
    audio_end = source.index("    std::vector<DecoderBlock> ar1;", audio_start)
    audio = source[audio_start:audio_end]
    source = source[:audio_start] + source[audio_end:]
    source = replace_once(source, "    const Path shared=argv[8];", "    const Path shared=argv[3];")
    setup = '''    std::vector<Batch> batches;
    batches.emplace_back(std::move(headPair[1]),std::move(wide));
'''
    source = replace_once(source, setup, "")
    start = "    std::array<float,width> state{},last{};"
    loop = r'''    size_t requestIndex=0;
    bool allExact=true;
    std::string label, fixturePath, tapePath, rejectPath;
    for (; requests>>label; ++requestIndex) {
        size_t np=0, requested=0;
        requireOracle(bool(requests>>fixturePath>>np>>requested>>tapePath>>rejectPath),
                      "Invalid request list row");
        requireOracle(np>0 && np<contextSlots && requested>0,"Invalid request sizes");
        const auto budget=std::min(requested,contextSlots-np);
        const auto tape=tapeFrom(tapePath,budget,budget<requested?"capacity":"limit");
        const Path fixture=fixturePath;
        const auto prompt=readExact<int32_t>(fixture/"prompt.i32",np);
        batches.front().mismatches=0;
        batches.front().result.clear();
        std::cout<<"request_begin,"<<requestIndex<<','<<label<<','<<np<<std::endl;
'''
    end = '''    requireOracle(bool(std::cout),"Cannot write oracle trace");
    return errors?2:0;'''
    source = replace_once(source, end, r'''    allExact &= (errors==0);
    std::cout<<"request_end,"<<requestIndex<<','<<label<<','<<errors<<std::endl;
    }
    requireOracle(requests.eof() && requestIndex>=2 && bool(std::cout),"Incomplete request sequence");
    std::cout<<"request_total,"<<requestIndex<<std::endl;
    return allExact?0:2;''')
    head, body = source.split(start, 1)
    body, tail = body.split("    allExact &=", 1)
    body = start + body
    old = '''    const auto prefill=[&]() {
        for (auto& block : ar1) for (auto& entry : block.cache) {
            auto& past=*entry.first;
            std::fill_n(static_cast<uint16_t*>(past.pointer()),past.elements(),quantize(0,encoding(past)));
        }
'''
    replacement = r'''    const auto prefill=[&](bool requestReset) {
        size_t dirty=0, checked=0;
        for (auto& block : ar1) for (auto& entry : block.cache) {
            auto& past=*entry.first;
            auto* codes=static_cast<uint16_t*>(past.pointer());
            const auto zero=quantize(0,encoding(past));
            if (requestReset) dirty+=std::count_if(codes,codes+past.elements(),
                                                  [zero](auto code) { return code!=zero; });
            std::fill_n(codes,past.elements(),zero);
            if (requestReset) {
                requireOracle(std::all_of(codes,codes+past.elements(),[zero](auto code) { return code==zero; }),
                              "Native KV reset incomplete");
                checked+=past.elements();
            }
        }
        if (requestReset) {
            requireOracle(requestIndex==0 || dirty>0,"Previous request did not leave live KV");
            std::cout<<"request_reset,"<<requestIndex<<','<<dirty<<','<<checked<<'\n';
        }
'''
    body = replace_once(body, old, replacement)
    body = replace_once(body, "\n    prefill();", "\n    prefill(true);")
    body = replace_once(body, "\n        prefill();", "\n        prefill(false);")
    body = replace_once(body, '''        const char* path=std::getenv("PV_GLM_REJECT_PLAN");
        if (!path) throw std::runtime_error("Expected rejection plan");
        std::ifstream plan(path);''', "        std::ifstream plan(rejectPath);")
    body = replace_once(body, '''                for(size_t h=0;h<numHeads;++h) {
                    requantizeFast(input+h*n*headDimension,dest+(h*contextSlots+pos)*headDimension,
                                   accepted*headDimension,encoding(delta),encoding(past));
                }''', '''                const auto from=encoding(delta), to=encoding(past);
                qwen::writeKvPrefix(input,dest,numHeads,headDimension,n,contextSlots,pos,accepted,
                    [&](const uint16_t* src,uint16_t* dst,size_t count) {
                        requantizeFast(src,dst,count,from,to);
                    });''')
    body = "".join("    "+line if line.strip() else line for line in (audio+body).splitlines(keepends=True))
    return head + setup + loop + body + "        allExact &=" + tail.replace(
        '\n    std::cout<<"request_end,', '\n        std::cout<<"request_end,', 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="shared-reject.cc from the archived GLM probe")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(generate(args.source.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    main()
