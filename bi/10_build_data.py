import csv
import sqlite3
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SOURCES = {
    2021: 'https://i.transport.mos.ru/flyover/kicksharing',
    2024: 'https://transport.mos.ru/mostrans/all_news/122222',
    2025: 'https://transport.mos.ru/mostrans/all_news/127688',
}


# собираем таблицы для Superset из городского CSV и результатов модели
# path -> файл SQLite. model_metrics -> CSV со счётчиками Spark
def build_database(path, model_metrics):
    with sqlite3.connect(path) as con:
        con.executescript('''
            DROP TABLE IF EXISTS city_seasons;
            DROP TABLE IF EXISTS city_totals_2021;
            DROP TABLE IF EXISTS city_averages;
            DROP TABLE IF EXISTS city_peak;
            DROP TABLE IF EXISTS availability;
            CREATE TABLE city_seasons (season TEXT, trips_m REAL, source TEXT);
            CREATE TABLE city_totals_2021 (period TEXT, trips_m REAL, source TEXT);
            CREATE TABLE city_averages (period TEXT, daily_k INTEGER, source TEXT);
            CREATE TABLE city_peak (day TEXT, trips INTEGER, source TEXT);
            CREATE TABLE availability (
                zone TEXT, day_type TEXT, time_window TEXT, radius_m INTEGER,
                planned INTEGER, valid INTEGER, before_count INTEGER, after_count INTEGER
            );
        ''')
        with (PROJECT / 'data/city_statistics.csv').open(encoding='utf-8', newline='') as source:
            city = list(csv.DictReader(source))
        # сезонные суммы, средние за день и максимум за сутки идут в разные таблицы
        for table, measure, convert in [
            ('city_seasons', 'season_total', float), ('city_peak', 'peak_day', int),
        ]:
            con.executemany(f'INSERT INTO {table} VALUES (?,?,?)', [
                (r['period'], convert(r['value']), r['source_url'])
                for r in city if r['indicator'] == measure
            ])
        average_periods = {'Август': 'Август (31 день)', 'Весь сезон': 'Сезон (апрель–ноябрь)'}
        con.executemany('INSERT INTO city_averages VALUES (?,?,?)', [
            (average_periods[r['period']], int(r['value']), r['source_url'])
            for r in city if r['indicator'] == 'daily_mean'
        ])
        con.executemany('INSERT INTO city_totals_2021 VALUES (?,?,?)', [
            ('Весь сезон' if r['indicator'] == 'season_total' else 'Август',
             float(r['value']), r['source_url'])
            for r in city
            if (r['indicator'], r['period']) in {('season_total', '2021'), ('month_total', 'Август 2021')}
        ])
        # берём исходные счётчики, чтобы Superset пересчитывал доли после фильтрации
        with model_metrics.open(encoding='utf-8-sig', newline='') as source:
            reader = csv.reader(source, delimiter=';')
            next(reader)
            rows = [(*row[:3], *map(int, row[3:8])) for row in reader]
        assert len(rows) == 72
        con.executemany('INSERT INTO availability VALUES (?,?,?,?,?,?,?,?)', rows)


if __name__ == '__main__':
    build_database(Path(sys.argv[1]), PROJECT / 'data/metrics-1.csv')
