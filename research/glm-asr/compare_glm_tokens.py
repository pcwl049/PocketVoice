"""Compare GLM native AR1 output with official BF16 token and EOS evidence."""
import argparse
import json
from pathlib import Path


def read_rows(file):
    text = file.read_text(encoding="utf-8")
    if text.lstrip().startswith("["):
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def basename(wav):
    return wav.replace("\\", "/").rsplit("/", 1)[-1]


def records(rows):
    lookup = {}
    for row in rows:
        key = basename(row["wav"])
        if key in lookup:
            raise ValueError(f"Repeated reference WAV {key}")
        lookup[key] = row.get("bf16", row)
    return lookup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("htp", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tokenizer", type=Path)
    parser.add_argument("--require-complete", action="store_true",
                        help="require one device observation for every reference WAV")
    args = parser.parse_args()
    bf16 = records(read_rows(args.reference))
    observed = read_rows(args.htp)
    tokenizer = None
    if args.tokenizer:
        from transformers import AutoTokenizer
        tokenizer = AutoTokenizer.from_pretrained(args.tokenizer, local_files_only=True)
    result = []
    seen = set()
    for row in observed:
        key = basename(row["wav"])
        if key in seen:
            raise ValueError(f"Repeated device WAV {key}")
        seen.add(key)
        expected = bf16[key]
        actual_tokens = row["output_tokens"]
        expected_tokens = expected["tokens"]
        first_difference = next((i for i, (a, b) in enumerate(zip(actual_tokens, expected_tokens))
                                 if a != b), None)
        if first_difference is None and len(actual_tokens) != len(expected_tokens):
            first_difference = min(len(actual_tokens), len(expected_tokens))
        item = dict(wav=key, exact_tokens=first_difference is None,
                    exact_stop=row["stop"] == expected["stop"], first_difference=first_difference,
                    htp_tokens=actual_tokens, bf16_tokens=expected_tokens,
                    htp_stop=row["stop"], bf16_stop=expected["stop"], status=row["status"],
                    htp_seconds=row.get("elapsed_s"))
        if tokenizer:
            item.update(
                htp_text=tokenizer.decode(actual_tokens, skip_special_tokens=True),
                bf16_text=tokenizer.decode(expected_tokens, skip_special_tokens=True),
            )
        result.append(item)
    total = sum(row["exact_tokens"] and row["exact_stop"] and row["status"] == 0 for row in result)
    if not result:
        raise ValueError("No device results")
    if args.require_complete and seen != bf16.keys():
        raise ValueError(f"Missing device WAVs: {sorted(bf16.keys() - seen)}")
    args.output.write_text(json.dumps(dict(exact=total, cases=len(result), rows=result),
                                         ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{total}/{len(result)} exact tokens and stop reason")


if __name__ == "__main__":
    main()
