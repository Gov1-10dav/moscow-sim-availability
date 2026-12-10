import argparse
import csv
import json
import sys
from importlib import import_module
from pathlib import Path
from time import perf_counter

from pyspark.sql import SparkSession, functions as F

model = import_module('04_experiment')
snapshot_source = import_module('03_snapshots')


# SNAPSHOT_SCHEMA -> имена и типы полей входного CSV
# GROUP -> признаки, по которым считаем отдельный результат
SNAPSHOT_SCHEMA = ('slot INT, zone INT, weekend INT, period INT, '
                   'west INT, center INT, east INT')
GROUP = ('zone', 'weekend', 'period', 'radius')
ZONES = ('Деловой узел', 'Жилая зона', 'Рекреационная зона')
PERIODS = ('08:00–10:00', '12:00–14:00', '18:00–20:00', '20:00–22:00')


# для каждой точки и радиуса отмечаем, какие площадки входят в зону поиска
# w, c, e -> 1 для площадки внутри радиуса и 0 для площадки за его пределами
def masks(spark):
    """Prepare a six-row spatial join dimension for the model's geometry."""
    records = [
        (radius, origin, *(int((site - origin) ** 2 + 80 ** 2 <= radius ** 2) for site in model.x_site))
        for radius in model.radii
        for origin in (-200, 200)
    ]
    sql_rows = ', '.join('(' + ', '.join(map(str, row)) + ')' for row in records)
    return spark.sql('SELECT * FROM VALUES ' + sql_rows + ' AS m(radius, origin, w, c, e)')


# готовим Parquet для расчёта. copies -> число повторов исходного набора
def save_snapshots(spark, original_path, path, copies, workers):
    # Repeat independently keyed rows only to stress the pipeline.
    # This leaves the rate profile and availability unchanged.
    # Передаём Hadoop обычные пути, чтобы пробелы и кириллица не кодировались как URL.
    base = spark.read.parquet(str(original_path))
    base = base.withColumn('base_key', F.col('slot') * 3 + F.col('zone'))
    snapshot_count = snapshot_source.SNAPSHOT_COUNT
    rows = spark.range(0, snapshot_count * copies, numPartitions=workers)
    data = (
        rows.withColumn('base_key', F.pmod('id', F.lit(snapshot_count)).cast('int'))
        .join(F.broadcast(base), 'base_key')
        .select(
            F.expr(f'id DIV {snapshot_count}').alias('replica'), 'slot', 'zone', 'weekend',
            'period', 'west', 'center', 'east',
        )
    )
    data.write.partitionBy('zone', 'weekend').parquet(str(path))


# проверяем доступность по снимкам до и после переноса и собираем итоги по группам
# near_before и near_after -> число самокатов рядом с точкой в каждом сценарии
def calculate(spark, path):
    snapshots = spark.read.parquet(str(path))
    west, center, east = [F.col(name) for name in ('west', 'center', 'east')]
    move_west = F.when((west == 0) & (center == 0) & (east >= 2), 1).otherwise(0)
    move_east = F.when((east == 0) & (center == 0) & (west >= 2), 1).otherwise(0)
    w, c, e = (F.col(name) for name in ('w', 'c', 'e'))
    nearby = snapshots.crossJoin(F.broadcast(masks(spark))).select(
        *GROUP,
        (west * w + center * c + east * e).alias('near_before'),
        ((west + move_west - move_east) * w + center * c +
         (east + move_east - move_west) * e).alias('near_after')
    )
    # planned считает все проверки, valid считает и нули, но пропускает NULL
    return nearby.groupBy(*GROUP).agg(
        F.count('*').alias('planned'),
        F.count('near_before').alias('valid'),
        F.sum(F.when(F.col('near_before') > 0, 1).otherwise(0)).alias('before'),
        F.sum(F.when(F.col('near_after') > 0, 1).otherwise(0)).alias('after'),
        F.sum('near_before').alias('supply')
    ).orderBy(*GROUP).collect()


# сверяем счётчики Spark с контрольным расчётом из 04_experiment.py
# для нагрузочного набора умножаем контрольные счётчики на число повторов
def validate(records, copies):
    reference, _ = model.experiment()
    observed = {
        tuple(row[name] for name in GROUP): [row[n] for n in ('valid', 'before', 'after', 'supply')]
        for row in records
    }
    expected = {key: [n * copies for n in values] for key, values in reference.items()}
    if expected != observed:
        raise RuntimeError('Spark did not reproduce the original experiment')
    for row in records:
        planned = (20 if row.weekend == 0 else 8) * 8 * 2 * copies
        if row.planned != planned:
            raise RuntimeError('Unexpected number of scheduled point–time pairs')


# добавляем к счётчикам проценты доступности и полноты и сохраняем их в CSV
# records -> по одной строке на зону, тип дня, окно и радиус
def save_metrics(path, records):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, delimiter=';')
        writer.writerow(['Зона', 'Тип дня', 'Окно', 'Радиус, м', 'Запланировано', 'Валидные пары',
                         'Доступно до', 'Доступно после', 'До, %', 'После, %',
                         'Прирост, п. п.', 'Полнота, %', 'Среднее число самокатов до'])
        for row in records:
            values = (
                100 * row.before / row.valid, 100 * row.after / row.valid,
                100 * (row.after - row.before) / row.valid, 100 * row.valid / row.planned,
                row.supply / row.valid
            )
            writer.writerow([ZONES[row.zone], ('Будни', 'Выходные')[row.weekend], PERIODS[row.period],
                             row.radius, row.planned, row.valid, row.before, row.after,
                             *(f'{x:.2f}'.replace('.', ',') for x in values)])


# запускаем Spark, читаем CSV и повторяем расчёт для каждого значения --copies
# если --input-csv передан, берём указанный файл. Иначе генерируем снимки сами
def run():
    parser = argparse.ArgumentParser(description='Run the coursework experiment in Apache Spark.')
    parser.add_argument('--output', type=Path, required=True, help='New directory for data and results')
    parser.add_argument('--input-csv', type=Path, help='Optional CSV of the original model exported by Kafka')
    parser.add_argument('--copies', type=int, nargs='+', default=[1, 1000])
    parser.add_argument('--workers', type=int, default=4)
    options = parser.parse_args()
    if options.workers < 1 or any(n < 1 for n in options.copies) or len(set(options.copies)) != len(options.copies):
        parser.error('workers must be positive and copies must contain distinct positive integers')
    root = options.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    builder = (
        SparkSession.builder.master(f'local[{options.workers}]')
        .appName('Moscow scooter availability')
        .config('spark.ui.enabled', 'false')
        .config('spark.driver.bindAddress', '127.0.0.1')
        .config('spark.driver.host', '127.0.0.1')
        .config('spark.sql.shuffle.partitions', str(max(4, options.workers * 2)))
        .config('spark.sql.warehouse.dir', str(root / 'warehouse'))
        .config('spark.local.dir', str(root / 'spark-tmp'))
    )
    spark = builder.getOrCreate()
    spark.sparkContext.setLogLevel('ERROR')
    reports = []
    try:
        if options.input_csv is None:
            input_csv = root / 'model_input.csv'
            snapshot_source.write_snapshots(input_csv, snapshot_source.original_snapshots())
        else:
            input_csv = options.input_csv.resolve(strict=True)
        source = root / 'model_input.parquet'
        spark.read.schema(SNAPSHOT_SCHEMA).csv(str(input_csv)).write.parquet(str(source))
        for copies in options.copies:
            output = root / f'snapshots-{copies}.parquet'
            start = perf_counter()
            save_snapshots(spark, source, output, copies, options.workers)
            saved = perf_counter()
            metrics = calculate(spark, output)
            computed = perf_counter()
            validate(metrics, copies)
            save_metrics(root / f'metrics-{copies}.csv', metrics)
            report = {
                'copies': copies,
                'input_rows': sum(row.planned for row in metrics) // 6,
                'planned_point_time_radius_rows': sum(row.planned for row in metrics),
                'output_groups': len(metrics),
                'parquet_bytes': sum(p.stat().st_size for p in output.rglob('*.parquet')),
                'parquet_write_sec': round(saved - start, 3),
                'parquet_read_and_compute_sec': round(computed - saved, 3),
                'matches_original_experiment': True,
            }
            reports.append(report)
            print(json.dumps(report), flush=True)
        (root / 'run-report.json').write_text(json.dumps({
            'spark_version': spark.version,
            'java_version': spark._jvm.java.lang.System.getProperty('java.version'),
            'python_version': '.'.join(map(str, sys.version_info[:3])),
            'master': spark.sparkContext.master,
            'input_source': 'Kafka CSV' if options.input_csv is not None else 'Model CSV',
            'runs': reports,
        }, indent=2) + '\n', encoding='utf-8')
    finally:
        spark.stop()


if __name__ == '__main__':
    run()
