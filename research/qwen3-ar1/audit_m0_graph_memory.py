"""Summarize static HTP graph memory fields from frozen M0 Contexts."""
import argparse
import json
from pathlib import Path, PurePosixPath
from tarfile import open as open_tar


MEMORY_FIELDS = ("ioTensorSize", "opDataSize", "constSize", "ddrTensorSize", "sharedWeightsSize")


def audit(archive, manifest):
    report = {}
    for model in ("06", "17"):
        frozen = manifest["models"][model]
        expected = {**frozen["contexts"], **{name: frozen["bundle"][name]
                    for name in ("audio_cnn.bin", "audio_window.bin", "head.bin")}}
        if frozen["slots"] != 128 or len(expected) != 10:
            raise ValueError(f"Unexpected M0 Context set for {model}")
        receipt = archive.extractfile(f"./{model}-sources.txt").read().decode("utf-8").splitlines()
        paths = [line.split(maxsplit=1) for line in receipt]
        observed = {PurePosixPath(path).name: digest for digest, path in paths}
        if observed != expected or len(paths) != len(expected):
            raise ValueError(f"Context identity does not match the frozen {model} manifest")

        contexts = {}
        for name, digest in expected.items():
            raw = archive.extractfile(f"./{model}-{Path(name).stem}.json")
            info = json.load(raw)["info"]
            graphs = {}
            for item in info["graphs"]:
                graph = item["info"]
                blob = graph["graphBlobInfo"]
                mem = graph["graphBlobInfoV2"]
                if (blob["version"] != "QNN_SYSTEM_CONTEXT_HTP_GRAPH_INFO_BLOB_VERSION_V1"
                        or mem["version"] != "QNN_SYSTEM_CONTEXT_HTP_GRAPH_INFO_BLOB_VERSION_V2"
                        or graph["graphName"] in graphs):
                    raise ValueError(f"Unexpected graph metadata layout for {model} {name}")
                graphs[graph["graphName"]] = {
                    **{key: mem[key] for key in MEMORY_FIELDS},
                    **{key: blob["info"][key] for key in ("spillFillBufferSize", "vtcmSize")},
                }
            if len(graphs) != info["numGraphs"]:
                raise ValueError(f"Graph count mismatch for {model} {name}")
            if name.startswith("shared-") and set(graphs) != {"layer0_ar1", "decoder_ar64"}:
                raise ValueError(f"Frozen decoder widths missing from {model} {name}")
            contexts[name] = dict(source_sha256=digest, build_id=info["buildId"], graphs=graphs)
        report[model] = contexts
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("archive", type=Path, help="tar.gz with QAIRT metadata JSON and source SHA files")
    args = parser.parse_args()
    with open_tar(args.archive, "r:gz") as archive:
        print(json.dumps(audit(archive, json.loads(args.manifest.read_text(encoding="utf-8"))), indent=2))
