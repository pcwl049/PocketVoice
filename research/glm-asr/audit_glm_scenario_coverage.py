"""Recompute GLM accuracy by scenario and count distinct source recordings."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import json
import re
import unicodedata

from compare_glm_tokens import basename
from score_glm_ascend import METRICS, digest, edit_distance, indexed, read, units, validate_tape


def words(text):
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    return re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)*", normalized)


def group(root, results, fixtures, references, tokenizer, native_fixtures=None):
    actual = indexed([{**row, "wav": basename(row["wav"])} for row in read(root / results / "results.json")])
    expected = indexed([{**row, "wav": basename(row["wav"])} for row in read(fixtures)
                        if basename(row["wav"]) in references])
    if not actual.keys() == expected.keys() == references.keys():
        raise ValueError(f"Scenario coverage mismatch: {results}")
    native = expected
    if native_fixtures:
        native = indexed([{**row, "wav": basename(row["wav"])} for row in read(native_fixtures)
                          if basename(row["wav"]) in references])
        if native.keys() != expected.keys():
            raise ValueError(f"Native fixture coverage differs: {results}")
    for wav, observation in actual.items():
        source, label, metric, transcript = references[wav]
        fixture = expected[wav]
        bf16 = fixture["bf16"]
        if (observation["status"] != 0 or any(observation[key] != native[wav][key]
                for key in ("name", "tokens", "audio_tokens"))
                or any(native[wav][key] != fixture[key] for key in ("tokens", "audio_tokens"))):
            raise ValueError(f"Unqualified scenario observation: {wav}")
        if native_fixtures:
            for file in ("prompt.i32", "input_features.f32"):
                if digest(native_fixtures.parent / native[wav]["name"] / file) != digest(
                        fixtures.parent / fixture["name"] / file):
                    raise ValueError(f"Clean control used different HTP and BF16 input: {wav}/{file}")
        split = words if metric == "WER" else units
        human = split(transcript)
        row = dict(wav=wav, source=source, scenario=label, metric=metric, units=len(human))
        for mode, tape, stop in (("htp", observation["output_tokens"], observation["stop"]),
                                  ("bf16", bf16["tokens"], bf16["stop"])):
            validate_tape(wav, mode, tape, stop, fixture["tokens"])
            row[f"{mode}_edits"] = edit_distance(human, split(tokenizer.decode(tape, skip_special_tokens=True)))
            row[f"{mode}_stop"] = stop
        row["exact_tokens_and_stop"] = (observation["output_tokens"] == bf16["tokens"]
                                        and observation["stop"] == bf16["stop"])
        yield row


def totals(rows):
    return dict(clips=len(rows), recordings=len({r["source"] for r in rows}), units=sum(r["units"] for r in rows),
                htp_edits=sum(r["htp_edits"] for r in rows), bf16_edits=sum(r["bf16_edits"] for r in rows),
                exact_tokens_and_stop=sum(r["exact_tokens_and_stop"] for r in rows),
                htp_stops=Counter(r["htp_stop"] for r in rows), bf16_stops=Counter(r["bf16_stop"] for r in rows))


def audit(args, tokenizer):
    args_root = args.scenarios
    corpus = indexed(read(args.ascend_manifest)["rows"])
    whisper = read(args_root / "whispered-fixtures/provenance.json")["rows"]
    cantonese = read(args_root / "fleurs-cantonese/manifest.json")["rows"]
    attenuation = read(args_root / "attenuated-pcm/provenance.json")
    sources = {row["source"] for row in attenuation}
    if {(row["source"], row["attenuation_db"]) for row in attenuation} != {
            (source, db) for source in sources for db in (18, 30)} or len(attenuation) != len(sources)*2:
        raise ValueError("Expected two gain variants per clean sample")
    for row in attenuation:
        if row["label"] != corpus[row["source"]]["language"]:
            raise ValueError(f"Gain provenance language mismatch: {row['wav']}")

    def ascend(wav, gain):
        row = corpus[wav]
        lang = row["language"]
        return ("ASCEND/" + row["id"], f"{gain}/{lang}", METRICS[lang], row["transcription"])

    fixtures = args.fixtures
    groups = (
        ("real-whisper", "real-whisper-fixtures",
         {r["wav"]: ("Expresso/" + r["wav"], "whisper/en", "WER", r["reference"]) for r in whisper}),
        ("cantonese-htp", "fleurs-cantonese-fixtures",
         {r["wav"]: ("FLEURS/yue/" + r["wav"], "natural/yue", "CER", r["transcript"]) for r in cantonese}),
        ("attenuated-three-levels", "attenuated-fixtures",
         {r["wav"]: ascend(r["source"], f"-{r['attenuation_db']}dB") for r in attenuation}),
    )
    rows = [row for name, fixture, refs in groups
            for row in group(args_root, name, fixtures / fixture / "manifest.json", refs, tokenizer)]
    rows.extend(group(args_root, "full-prompt-ar1", fixtures / "portable-fixtures/manifest.json",
                      {wav: ascend(wav, "clean_control") for wav in sources}, tokenizer,
                      native_fixtures=fixtures / "fixtures/manifest.json"))
    study = read(args.ascend_score)
    if not study["paired_bf16"]:
        raise ValueError("Missing paired ASCEND report")
    controls = {r["source"] for r in rows if r["scenario"].startswith("clean_control/")}
    for row in indexed(study["rows"]).values():
        source = "ASCEND/" + row["id"]
        if source in controls:
            raise ValueError("ASCEND stratified set overlaps the gain controls")
        rows.append(dict(wav=row["wav"], source=source, scenario="natural/" + row["language"],
                         metric=METRICS[row["language"]],
                         **{key: row[key] for key in ("units", "htp_edits", "bf16_edits", "htp_stop", "bf16_stop")},
                         exact_tokens_and_stop=row["exact_tokens"] and row["exact_stop"]))
    by_scenario = defaultdict(list)
    for row in rows:
        by_scenario[row["scenario"]].append(row)
    return dict(observations=len(rows), distinct_recordings=len({r["source"] for r in rows}),
                whisper_speakers=len({row["speaker"] for row in whisper}), tokenizer_sha256=digest(args.tokenizer),
                ascend_score_sha256=digest(args.ascend_score),
                scenarios={label: totals(group) for label, group in sorted(by_scenario.items())},
                cantonese_eos_only=totals([r for r in by_scenario["natural/yue"]
                                          if r["htp_stop"] == r["bf16_stop"] == "eos"]),
                rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("scenarios", "fixtures", "ascend-manifest", "ascend-score", "tokenizer", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    from tokenizers import Tokenizer

    report = audit(args, Tokenizer.from_file(str(args.tokenizer)))
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, indent=2) + "\n")
