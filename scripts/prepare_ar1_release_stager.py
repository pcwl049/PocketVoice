"""Generate the device-side --stager used by the isolated AR1 short and soak tests."""
import argparse
from pathlib import Path, PurePosixPath
import shlex


def android_path(value):
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts or "\n" in value or "\r" in value:
        raise argparse.ArgumentTypeError("Expected an absolute Android source path")
    return shlex.quote(str(path))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for variant in ("06", "17"):
        parser.add_argument("--model-" + variant, nargs=3, type=android_path, required=True,
                            metavar=("BUNDLE", "CONTEXTS", "TOKENIZER"))
    parser.add_argument("--model-06-head", type=android_path, metavar="FILE",
                        help="Stage an alternate 0.6B Head bound by the model manifest")
    parser.add_argument("output", type=Path, help="New local shell script for --stager / -Stager")
    args = parser.parse_args()
    cases = []
    for name, paths in (("06", args.model_06), ("17", args.model_17)):
        bundle, contexts, tokenizer = paths
        head = args.model_06_head if name == "06" and args.model_06_head else '"$bundle/head.bin"'
        cases.append(f'    {name}) bundle={bundle}; contexts={contexts}; tokenizer={tokenizer}; head={head} ;;')
    script = """#!/system/bin/sh
set -eu
[ "$#" -ge 1 ] && [ "$#" -le 2 ] && [ "${2:-private}" = private ] || exit 2
case "$1" in
""" + "\n".join(cases) + """
    *) exit 2 ;;
esac
app=/data/user/0/com.stt.mobile.ar1validation
uid=$(stat -c %u "$app")
gid=$(stat -c %g "$app")
if [ ! -d "$app/files" ]; then
    mkdir "$app/files"
    chown "$uid:$gid" "$app/files"
    restorecon "$app/files"
fi
dest="$app/files/ar1-$1"
mkdir "$dest"
mkdir "$dest/tokenizer"
for file in audio_cnn.bin audio_window.bin embedding.fp16 mel_filters.f32 rope.raw norm.raw prefix.i32 suffix.i32; do
    cp "$bundle/$file" "$dest/"
done
cp "$head" "$dest/head.bin"
for block in 0 1 2 3 4 5 6; do
    cp "$contexts/shared-$block.bin" "$dest/"
    mkdir "$dest/block-$block"
    for layer in 0 1 2 3; do
        for kind in key value; do
            cp "$bundle/block-$block/new_${kind}_$layer.raw" "$dest/block-$block/"
        done
    done
done
for file in vocab.json merges.txt tokenizer_config.json; do
    cp "$tokenizer/$file" "$dest/tokenizer/"
done
printf '%s-128\\n' "$1" > "$dest/qwen3_ar1.txt"
chown -R "$uid:$gid" "$dest"
restorecon -RF "$dest"
"""
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(script)


if __name__ == "__main__":
    main()
