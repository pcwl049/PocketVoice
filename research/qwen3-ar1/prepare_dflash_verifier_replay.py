"""Build a strict-window probe source that reads frozen DFlash proposals per anchor."""
import argparse
from pathlib import Path


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("Strict-window capture source does not match the expected version")
    return source.replace(old, new)


def prepare(source):
    source = replace_once(source, "        bool injected=false;", """        const char* path = std::getenv("PV_DFLASH_PROPOSALS");
        if (!path || lane || capturePath) throw std::runtime_error("Expected DFlash replay without injection");
        std::ifstream proposals(path);
        if (!proposals) throw std::runtime_error("Cannot open DFlash proposals");
        bool injected=false;""")
    start = source.index("            for (size_t laneIndex=0;laneIndex<rows;")
    end = source.index("            std::array<float,oracleWidth*modelWidth>", start)
    source = source[:start] + """            const auto roundStart = Clock::now();
            const auto nativeBefore = nativeMs;
            size_t anchor;
            if (!(proposals >> anchor) || anchor != matched-1)
                throw std::runtime_error("DFlash anchor differs from native publication cursor");
            for (auto& id : proposed)
                if (!(proposals >> id) || id < 0 || id >= static_cast<int32_t>(vocabularySize))
                    throw std::runtime_error("Missing or invalid DFlash candidate");
""" + source[end:]
    source = replace_once(source, "            matched+=acceptedRows+corrected;", """            const double roundMs = ms(roundStart);
            std::cout<<"dflash_round,"<<matched-1<<','<<roundMs<<','<<nativeMs-nativeBefore<<'\\n';
            matched+=acceptedRows+corrected;""")
    return replace_once(source, '        std::cout<<"strict_summary,', '''        std::string extra;
        if (proposals >> extra || !proposals.eof()) throw std::runtime_error("Unused DFlash proposals");
        std::cout<<"strict_summary,''')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(prepare(args.source.read_text()), encoding="utf-8")
