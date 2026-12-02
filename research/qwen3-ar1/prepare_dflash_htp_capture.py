"""Generate a single-utterance, five-feature capture variant of the stock AR1 runner."""
import argparse
from pathlib import Path


def prepare(source, output):
    text = source.read_text(encoding="utf-8")
    def insert_before(anchor, extra):
        nonlocal text
        if text.count(anchor) != 1:
            raise ValueError(f"Unexpected AR1 source near {anchor}")
        text = text.replace(anchor, extra + anchor)

    insert_before("    void prepareHandoff(const Block& next)", r'''    void captureFeature(std::ofstream& stream, size_t block, size_t pos, size_t valid, size_t width) {
        if (block == 2 || block == 5) return;
        const bool internal = block == 0 || block == 3 || block == 6;
        const size_t layer = 4 * block + (internal ? 1 : 3);
        auto& feature = internal ? named(graph_->outputs,"_input_layernorm_2_Cast_output_0") : *output_;
        if (!valid || valid > width || feature.dims != std::vector<uint32_t>{1,static_cast<uint32_t>(width),modelWidth})
            throw std::runtime_error("Unexpected DFlash feature dimensions");
        const auto enc = encoding(feature);
        const auto offset = stream.tellp();
        if (!stream.write(static_cast<const char*>(feature.pointer()),valid * modelWidth * sizeof(uint16_t)))
            throw std::runtime_error("Failed to save DFlash features");
        std::cout << "dflash_rows," << layer << ',' << pos << ',' << valid << ',' << width << ',' << offset
                  << ',' << std::hexfloat << enc.scale << std::defaultfloat << ',' << enc.offset << '\n';
    }

''')
    insert_before("    const auto rope = readBinary<float>", r'''    const char* capturePath = std::getenv("PV_DFLASH_CAPTURE");
    if (argc != 7 || !capturePath || std::filesystem::exists(capturePath) || capacity != 256 ||
        std::getenv("PV_AR1_ALTERNATE") || std::getenv("PV_QWEN_VERIFY_ZH") || std::getenv("PV_QWEN_S0_PREFIX"))
        throw std::runtime_error("DFlash capture requires one 256-slot baseline request and a fresh output path");
    std::ofstream featureStream(capturePath,std::ios::binary);
    if (!featureStream) throw std::runtime_error("Cannot open DFlash feature output");
''')
    insert_before("        }\n        return hidden;\n    };", "            blocks[i].captureFeature(featureStream,i,position,1,1);\n")
    insert_before("            }\n            std::copy_n(hiddenBlock.begin()+(valid-1)",
                  "                prefill[i].captureFeature(featureStream,i,pos,valid,width);\n")
    insert_before('        vote.decodePolling(false);\n        std::cout << "inference_ms,', '''        featureStream.close();
        if (!featureStream) throw std::runtime_error("Incomplete DFlash feature output");
''')
    output.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    prepare(args.source, args.output)
