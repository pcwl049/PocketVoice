"""Score a frozen GLM ASCEND subset against its transcripts and optional BF16 tapes."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qwen3-ar1"))
from score_ascend import METRICS, edit_distance, units


CONTEXT_SLOTS = 128
MAX_NEW_TOKENS = 32
EOS_IDS = {59246, 59253, 59255}
VOCAB_SIZE = 59264


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def indexed(records):
    rows = {row["wav"]: row for row in records}
    if not rows or len(rows) != len(records):
        raise ValueError("Missing or duplicate WAV entries")
    return rows


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def validate_tape(wav, mode, tokens, stop, prompt_tokens, *, slots=CONTEXT_SLOTS, max_new_tokens=MAX_NEW_TOKENS):
    if not 0 < prompt_tokens < slots or max_new_tokens < 1:
        raise ValueError(f"Invalid {mode} prompt or generation budget: {wav}")
    available = slots - prompt_tokens
    budget = min(max_new_tokens, available)
    if not (0 < len(tokens) <= budget and all(type(token) is int and 0 <= token < VOCAB_SIZE for token in tokens)):
        raise ValueError(f"Invalid {mode} token count or vocabulary: {wav}")
    if EOS_IDS.intersection(tokens[:-1]):
        raise ValueError(f"Premature {mode} EOS: {wav}")
    expected_stop = "capacity" if available < max_new_tokens else "limit"
    if tokens[-1] in EOS_IDS:
        expected_stop = "eos"
    elif len(tokens) != budget:
        raise ValueError(f"Incomplete {mode} token tape: {wav}")
    if stop != expected_stop:
        raise ValueError(f"Invalid {mode} stop: {wav} ({stop}; expected {expected_stop})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("tokenizer", type=Path, help="tokenizer.json from the frozen checkpoint")
    parser.add_argument("output", type=Path)
    parser.add_argument("--bf16", action="store_true", help="require and pair all official BF16 tapes")
    args = parser.parse_args()

    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(args.tokenizer))
    root = args.study
    selection = read(root / "selection.json")
    target = indexed(selection["cases"])
    mobile = indexed(read(root / "mobile-fixtures" / "manifest.json"))
    result = read(root / "phone" / "results.json")
    observed = indexed(result["cases"])
    reference = indexed(read(root / "fixtures" / "manifest.json")) if args.bf16 else None
    if not (target.keys() == mobile.keys() == observed.keys()) or (
        reference is not None and reference.keys() != target.keys()
    ):
        raise ValueError("WAV coverage differs from the frozen selection")

    rows = []
    groups = defaultdict(list)
    for wav, sample in target.items():
        actual, fixture = observed[wav], mobile[wav]
        if (actual["name"], actual["tokens"], actual["audio_tokens"]) != (
            fixture["name"], fixture["tokens"], fixture["audio_tokens"]
        ):
            raise ValueError(f"HTP prompt differs from its frozen fixture: {wav}")
        if digest(root / "wav" / wav) != sample["sha256"] or sample["sha256"] != actual["sha256"]:
            raise ValueError(f"WAV fingerprint differs: {wav}")
        validate_tape(wav, "HTP", actual["output_tokens"], actual["stop"], fixture["tokens"])
        actual_text = tokenizer.decode(actual["output_tokens"], skip_special_tokens=True)
        human = units(sample["transcription"])
        row = {**sample, "units": len(human), "htp_text": actual_text,
               "htp_tokens": actual["output_tokens"], "htp_stop": actual["stop"],
               "htp_edits": edit_distance(human, units(actual_text))}
        if reference is not None:
            expected = reference[wav]
            if (fixture["tokens"], fixture["audio_tokens"]) != (expected["tokens"], expected["audio_tokens"]):
                raise ValueError(f"BF16 prompt metadata differs: {wav}")
            for file in ("prompt.i32", "input_features.f32"):
                if digest(root / "mobile-fixtures" / fixture["name"] / file) != digest(
                    root / "fixtures" / expected["name"] / file
                ):
                    raise ValueError(f"BF16 input differs from HTP input: {wav}/{file}")
            tape = expected["bf16"]
            validate_tape(wav, "BF16", tape["tokens"], tape["stop"], fixture["tokens"])
            expected_text = tokenizer.decode(tape["tokens"], skip_special_tokens=True)
            row.update(bf16_text=expected_text, bf16_tokens=tape["tokens"], bf16_stop=tape["stop"],
                       bf16_edits=edit_distance(human, units(expected_text)),
                       exact_tokens=row["htp_tokens"] == tape["tokens"],
                       exact_stop=row["htp_stop"] == tape["stop"])
        rows.append(row)
        groups[sample["language"]].append(row)

    totals = {}
    for language, clips in groups.items():
        total = sum(row["units"] for row in clips)
        fields = dict(metric=METRICS[language], clips=len(clips), units=total)
        for mode in ("htp", "bf16") if reference is not None else ("htp",):
            edits = sum(row[f"{mode}_edits"] for row in clips)
            fields[mode] = dict(edits=edits, rate_pct=100 * edits / total if total else None,
                                stops=Counter(row[f"{mode}_stop"] for row in clips))
        if reference is not None:
            fields["htp_minus_bf16_pp"] = (
                100 * (fields["htp"]["edits"] - fields["bf16"]["edits"]) / total if total else None
            )
            fields["exact_tokens_and_stop"] = sum(row["exact_tokens"] and row["exact_stop"] for row in clips)
        totals[language] = fields

    summary = dict(dataset=selection["dataset"], dataset_revision=selection["revision"],
                   split=selection["split"], model_revision=result["model_revision"],
                   paired_bf16=reference is not None, groups=totals, rows=rows)
    args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(totals, indent=2))


if __name__ == "__main__":
    main()
