#!/system/bin/sh
# Run inside a fresh staging tree with the four Contexts and the matched inputs.
set -eu
stage=${1:?absolute stage directory}
runtime=${2:?directory containing the device QNN libraries}
runner=${3:?absolute path to qnn-net-run}
output=${4:?fresh output directory}
for path in "$stage" "$runtime" "$runner" "$output"; do
    case "$path" in /*) ;; *) echo "Expected an absolute path: $path" >&2; exit 2 ;; esac
done
export LD_LIBRARY_PATH="$runtime${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export ADSP_LIBRARY_PATH="$runtime${ADSP_LIBRARY_PATH:+;$ADSP_LIBRARY_PATH}"
mkdir "$output"
for arm in slots-64 slots-128 ar1-tapped ar1-kv-a8; do
    case "$arm" in
        slots-*) context=shared.bin; slots=$arm; skip=',__' ;;
        *) context=layer0_w8a16.bin; slots=slots-128; skip='' ;;
    esac
    list="$stage/inputs/$slots/inputs.txt"
    test -s "$stage/$arm/$context"
    test "$(wc -l < "$list")" -eq 14
    awk -v root="$stage/inputs/$slots/" 'NF != 12 { exit 1 }
        { for (i = 1; i <= NF; i++) {
              split($i, a, ":=")
              if (index(a[2], root) != 1) exit 1
          } }' "$list"
    mkdir "$output/$arm"
    (
        cd "$output/$arm"
        set -x
        "$runner" --backend "$runtime/libQnnHtp.so" --retrieve_context "$stage/$arm/$context" \
            --input_list "$list$skip" --num_inferences 14 --perf_profile balanced \
            --profiling_level detailed --profiling_option optrace --output_dir "$output/$arm"
    ) > "$output/$arm/execution.txt" 2>&1
    test -s "$output/$arm/qnn-profiling-data.log"
done
