"""Compare the native PC converter and the fixed F01 FIR on existing D-dev speech."""
import argparse
from collections import defaultdict
from hashlib import file_digest, sha256
from io import BytesIO
import json
import math
from pathlib import Path
import subprocess
import wave

import numpy as np
from scipy.signal import resample_poly
import sherpa_onnx

from pv_next_ascend_packet import VALIDATION_SHA
from pv_next_eval import edits, load_jsonl, normalize, reference_text, require
from pv_next_stats import ClusterTotals, paired_cluster_bootstrap


SOURCE_RATE = 16000
RATES = (44100, 48000)
MODES = ("linear", "fir")
CONDITIONS = ("bandlimited_speech", "tone_12000hz")
TONES = (500, 3000, 6000, 8100, 9000, 10000, 12000, 15000, 20000)
EXPECTED_MODEL = {"model.int8.onnx": "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
                  "tokens.txt": "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read_pcm(data):
    with wave.open(BytesIO(data), "rb") as wav:
        require((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, SOURCE_RATE),
                "Expected mono 16 kHz PCM16")
        return wav.readframes(wav.getnframes())


def local_speech(root, language, metric):
    for entry in load_jsonl(root / "manifest.jsonl"):
        source = root / entry["audio_path"]
        payload = source.read_bytes()
        require(sha256(payload).hexdigest() == entry["audio_sha256"], "Frozen development audio changed")
        if source.suffix == ".wav":
            pcm = read_pcm(payload)
        else:
            pcm = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", "pipe:0",
                                  "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"], input=payload,
                                 capture_output=True, timeout=10, check=True).stdout
        require(len(pcm) == 2 * (entry["end_sample"] - entry["start_sample"]), "Decoded duration changed")
        yield (entry["utterance_id"], language, metric, entry["true_speaker_id"],
               reference_text(root.resolve(), entry), pcm)


def mixed_speech(manifest, archive):
    import pyarrow.parquet as parquet

    selected = {row["id"]: row for row in load_jsonl(manifest)}
    require(len(selected) == 48 and digest(archive) == VALIDATION_SHA, "Frozen development ASCEND scope changed")
    with parquet.ParquetFile(archive, pre_buffer=False) as source:
        for batch in source.iter_batches(batch_size=16, columns=["id", "path", "audio.bytes", "transcription"],
                                         use_threads=False):
            for item in batch.to_pylist():
                if item["id"] not in selected:
                    continue
                metadata = selected.pop(item["id"])
                payload = item["audio"]["bytes"]
                require(Path(item["path"]).name == metadata["source_file"]
                        and sha256(payload).hexdigest() == metadata["wav_sha256"], "Frozen mixed development audio changed")
                pcm = read_pcm(payload)
                require(sha256(pcm).hexdigest() == metadata["pcm_sha256"], "Frozen mixed development PCM changed")
                yield ("ascend-dev:" + item["id"], "mixed", "MER", str(metadata["original_speaker_id"]),
                       item["transcription"], pcm)
    require(not selected, "Missing development mixed-speech clip")


def native_input(pcm, rate, condition):
    original = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    divisor = math.gcd(SOURCE_RATE, rate)
    signal = resample_poly(original, rate // divisor, SOURCE_RATE // divisor).astype(np.float32) * 0.6
    if condition == "tone_12000hz":
        time = np.arange(len(signal), dtype=np.float64) / rate
        ramp = np.minimum(np.minimum(time, time[-1] - time) / 0.02, 1)
        signal += ((10 ** (-18 / 20)) * np.sin(2 * np.pi * 12000 * time + 0.317) * ramp).astype(np.float32)
    require(np.max(np.abs(signal)) < 1, "A controlled input clipped before conversion")
    return np.asarray(signal, dtype="<f4").tobytes()


def run_converter(tool, rate, mode, cadence, data):
    run = subprocess.run([str(tool), str(rate), mode, cadence], input=data, capture_output=True, timeout=15, check=True)
    return np.frombuffer(run.stdout, dtype="<f4"), int(run.stderr)


def decode(recognizer, samples):
    stream = recognizer.create_stream()
    stream.accept_waveform(SOURCE_RATE, samples)
    recognizer.decode_stream(stream)
    return stream.result.text


def native_tones(tool):
    report = []
    for rate in RATES:
        time = np.arange(rate // 4) / rate
        for frequency in TONES:
            stimulus = np.asarray(0.5 * np.sin(2 * np.pi * frequency * time + 0.317), dtype="<f4").tobytes()
            levels = {}
            for mode in MODES:
                output, _ = run_converter(tool, rate, mode, "mixed", stimulus)
                steady = output[1600:3200].astype(np.float64)
                levels[mode] = 20 * math.log10(max(float(np.sqrt(np.mean(steady * steady))) / (0.5 / math.sqrt(2)), 1e-15))
            report.append(dict(rate=rate, frequency_hz=frequency, relative_rms_db=levels))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("probe", "model", "aishell", "librispeech", "ascend-manifest", "ascend-validation", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    require(all(digest(args.model / leaf) == value for leaf, value in EXPECTED_MODEL.items()),
            "SenseVoice model differs from the prior development comparator")
    sources = [*local_speech(args.aishell, "mandarin", "CER"), *local_speech(args.librispeech, "english", "WER"),
               *mixed_speech(args.ascend_manifest, args.ascend_validation)]
    require(len(sources) == 228, "Unexpected development speech cohort size")
    args.out.mkdir()
    fixed = dict(scope="development speech resampled and optionally mixed with synthetic interference above the output Nyquist frequency",
                 rates=RATES, modes=MODES, conditions=CONDITIONS, speech_gain=0.6, tone_hz=12000,
                 tone_peak_dbfs=-18, tone_edge_ramp_ms=20, fir_taps=63, fir_cutoff_hz=7000, fir_window="Hamming",
                 spectral_probe_tones_hz=TONES, group_bootstrap_resamples=2000, group_bootstrap_seed=20261204,
                 model_sha256=EXPECTED_MODEL,
                 probe_sha256=digest(args.probe), input_count=len(sources))
    (args.out / "preregistered.json").write_text(json.dumps(fixed, indent=2) + "\n")
    model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(args.model / "model.int8.onnx"), tokens=str(args.model / "tokens.txt"),
        num_threads=2, provider="cpu", language="auto", use_itn=True)
    totals, rows, checked = defaultdict(dict), [], set()
    for uid, language, metric, group, reference, pcm in sources:
        expected = normalize(reference, metric)
        require(expected, "Empty development reference")
        for rate in RATES:
            for condition in CONDITIONS:
                data = native_input(pcm, rate, condition)
                edits_by_arm, timing = {}, {}
                for mode in MODES:
                    output, elapsed = run_converter(args.probe, rate, mode, "mixed", data)
                    if (rate, mode, condition) not in checked:
                        whole, _ = run_converter(args.probe, rate, mode, "whole", data)
                        require(whole.tobytes() == output.tobytes(), "Converter differed with packet cadence")
                        checked.add((rate, mode, condition))
                    text = decode(model, output)
                    edits_by_arm[mode] = sum(edits(expected, normalize(text, metric)))
                    timing[mode] = elapsed
                counts = totals[language, rate, condition].setdefault(group, [0, 0, 0])
                counts[0] += edits_by_arm["linear"]
                counts[1] += edits_by_arm["fir"]
                counts[2] += len(expected)
                rows.append(dict(id=uid, language=language, metric=metric, sample_rate=rate, condition=condition,
                                 input_sha256=sha256(data).hexdigest(), audio_ms=len(pcm) / 32,
                                 edits=edits_by_arm, reference_units=len(expected), converter_ns=timing))
        if len(rows) % 80 == 0:
            print(f"Processed {len(rows) // 4}/{len(sources)} speech clips", flush=True)
    summary = {}
    for (language, rate, condition), groups in sorted(totals.items()):
        combined = [ClusterTotals(key, base, units, candidate, units) for key, (base, candidate, units) in groups.items()]
        bounds = paired_cluster_bootstrap(combined, min_clusters=2, resamples=2000, seed=20261204)
        selected_rows = [row for row in rows if (row["language"], row["sample_rate"], row["condition"]) == (language, rate, condition)]
        seconds = sum(row["audio_ms"] for row in selected_rows) / 1000
        summary[f"{language}-{rate}-{condition}"] = dict(
            clips=len(selected_rows), clusters=bounds.n_clusters, rates=[bounds.baseline_rate, bounds.candidate_rate],
            delta_pp=bounds.point_difference_pp, ci_pp=[bounds.ci_low_pp, bounds.ci_high_pp],
            converter_ms_per_audio_second={mode: sum(row["converter_ns"][mode] for row in selected_rows) / 1e6 / seconds
                                           for mode in MODES})
    report = dict(scope="F01 native converter and offline SenseVoice CPU on D-dev", settings=fixed,
                  within_cadence_checks=len(checked), arms=summary, native_tones=native_tones(args.probe), observations=rows)
    (args.out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
