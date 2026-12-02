"""Build the repeated-window variant from the frozen on-device CTC experiment."""
import argparse
from pathlib import Path


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path, help="archived single-window live-ctc.cc")
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    source = args.source.read_text(encoding="utf-8")
    marker = "            if (offset==0 && draftReady)"
    if source.count(marker) != 1:
        raise ValueError("Expected the single-window CTC runner")
    start = source.index(marker)
    end = source.index("            if (proposal.size()<2)", start)
    replacement = """            if (draftReady && offset<speech.ids.size() &&
                (offset==0 || generated.back()==speech.ids[offset-1])) {
                const auto remaining=std::span<const int32_t>(speech.ids).subspan(offset);
                auto count=std::min({remaining.size(),static_cast<size_t>(batch.n),budget-offset});
                for (size_t i=0;i<count;++i) {
                    if (remaining[i]<0 || remaining[i]>=vocab || eos(remaining[i])) {
                        count=i;
                        break;
                    }
                }
                proposal=remaining.first(count);
            }
"""
    args.output.write_text(source[:start]+replacement+source[end:],encoding="utf-8",newline="\n")


if __name__ == "__main__":
    main()
