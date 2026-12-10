#!/bin/sh
# запускаем передачу снимков через Kafka, затем считаем доступность в Spark
set -eu

if [ "$#" -lt 2 ]; then
    printf '%s\n' 'Usage: sh 01_run_pipeline.sh KAFKA_ARCHIVE NEW_OUTPUT_DIR [--windows-packages PATH]'
    exit 2
fi

archive=$1
output=$2
shift 2
project=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# expected -> сумма из файла .sha512. actual -> сумма скачанного архива
expected=$(cat -- "$archive.sha512")
actual=$(sha512sum -- "$archive")
actual=${actual%% *}
case "$(printf '%s' "$expected" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
    *"$actual"*) ;;
    *) printf '%s\n' 'Kafka archive checksum mismatch' >&2; exit 1 ;;
esac

# распаковываем Kafka во временную папку, результаты сохраняем отдельно
runtime=$(mktemp -d /tmp/sim-kafka-runtime.XXXXXXXX)
trap 'case "$runtime" in /tmp/sim-kafka-runtime.*) rm -rf -- "$runtime";; esac' EXIT
mkdir -- "$output"
tar -xzf "$archive" -C "$runtime"
# Kafka готовит snapshots.csv, Spark берёт его для обычного и нагрузочного прогонов
python3 "$project/02_kafka_snapshot_stream.py" --kafka-home "$runtime/kafka_2.13-4.1.2" --output "$output/kafka"
sh "$project/05_run_wsl.sh" "$@" --input-csv "$output/kafka/snapshots.csv" \
    --output "$output/spark" --copies 1 1000
