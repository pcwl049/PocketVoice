"""Select the physical width of a frozen Qwen same-hidden Head crossover probe."""
import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="archived oracle-ar4-cross.cc")
    parser.add_argument("output", type=Path)
    parser.add_argument("--width", type=int, choices=(2, 4, 8), required=True)
    args = parser.parse_args()
    code = args.source.read_text(encoding="utf-8")
    anchor = "constexpr size_t oracleWidth = 4;"
    if code.count(anchor) != 1 or code.count('std::cout<<"head_cross,"') != 1:
        raise ValueError("Unexpected archived Head crossover source")
    width = args.width
    code = code.replace(anchor, f"constexpr size_t oracleWidth = {width};")
    for name in ("decoder", "head"):
        old = f"{name}_ar4"
        if f'"{old}"' not in code:
            raise ValueError(f"Missing archived graph binding: {old}")
        code = code.replace(old, f"{name}_ar{width}")
    args.output.write_text(code.replace("AR4", f"AR{width}"), encoding="utf-8")


if __name__ == "__main__":
    main()
