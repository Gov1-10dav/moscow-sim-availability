#!/bin/sh
set -eu

if [ "$#" -lt 2 ]; then
    printf '%s\n' 'Usage: sh run_pipeline.sh KAFKA_ARCHIVE NEW_OUTPUT_DIR [--windows-packages PATH]'
    exit 2
fi

archive=$1
output=$2
shift 2
project=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
expected=$(cat -- "$archive.sha512")
actual=$(sha512sum -- "$archive")
actual=${actual%% *}
case "$(printf '%s' "$expected" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
    *"$actual"*) ;;
    *) printf '%s\n' 'Kafka archive checksum mismatch' >&2; exit 1 ;;
esac

runtime=$(mktemp -d /tmp/sim-kafka-runtime.XXXXXXXX)
trap 'case "$runtime" in /tmp/sim-kafka-runtime.*) rm -rf -- "$runtime";; esac' EXIT
mkdir -- "$output"
tar -xzf "$archive" -C "$runtime"
python3 "$project/kafka_snapshot_stream.py" --kafka-home "$runtime/kafka_2.13-4.1.2" --output "$output/kafka"
sh "$project/run_wsl.sh" "$@" --input-csv "$output/kafka/snapshots.csv" \
    --output "$output/spark" --copies 1 1000
