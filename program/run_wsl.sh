#!/bin/sh
set -eu

if [ "${1:-}" = "--windows-packages" ]; then
    windows_packages=$2
    shift 2
    modules=$(mktemp -d -t simspark.XXXXXXXX)
    trap 'rm -f -- "$modules/pyspark" "$modules/py4j"; rmdir -- "$modules"' EXIT
    ln -s "$windows_packages/pyspark" "$modules/pyspark"
    ln -s "$windows_packages/py4j" "$modules/py4j"
    export PYTHONPATH="$modules"
    export SPARK_HOME="$windows_packages/pyspark"
fi

export SPARK_LOCAL_IP=127.0.0.1
python3 "$(dirname -- "$0")/run_spark.py" "$@"
