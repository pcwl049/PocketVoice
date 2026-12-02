"""Build a GLM diagnostic runner that can replace one identified Head choice."""
import argparse
import json
from pathlib import Path


def instrument(source, evidence):
    case, = [row for row in evidence["cases"] if row["input_projection"] == "stock"]
    index, observed, replacement = case["token_index"], case["observed"], case["reference"]
    full = case["fp32_head_same_hidden"]["top5"][0][0]
    if (replacement != full or observed == replacement or not 0 <= index < 128
            or not all(0 <= token < 59264 for token in (observed, replacement))):
        raise ValueError("Evidence does not identify a frozen first divergent choice")
    start = "        for (size_t i = 0; i < budget; ++i) {"
    prev = "            const int32_t token = std::max_element(codes,codes+vocab)-codes;"
    if source.count(start) != 1 or source.count(prev) != 1:
        raise ValueError("Unknown GLM runner source")
    source = source.replace(start, """        const bool intervene = std::getenv("PV_GLM_INTERVENE_HEAD") != nullptr;
        for (size_t i = 0; i < budget; ++i) {""")
    return source.replace(prev, f"""            int32_t token = std::max_element(codes,codes+vocab)-codes;
            if (intervene && i == {index}) {{
                if (token != {observed}) throw std::runtime_error("Unexpected original Head token");
                std::cout << "head_intervention," << i << ',' << token << ',' << {replacement} << '\\n';
                token = {replacement};
            }}""")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for path in ("source", "evidence", "output"):
        cli.add_argument(path, type=Path)
    args = cli.parse_args()
    source = args.source.read_text(encoding="utf-8")
    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    with args.output.open("x", encoding="utf-8") as out:
        out.write(instrument(source, evidence))
