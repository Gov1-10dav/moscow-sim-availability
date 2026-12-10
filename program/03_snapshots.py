import csv
from importlib import import_module
from random import Random

model = import_module('04_experiment')


# FIELDS -> порядок полей в сообщении Kafka и в строке CSV
FIELDS = ('slot', 'zone', 'weekend', 'period', 'west', 'center', 'east')
SNAPSHOT_COUNT = 28 * 4 * 8 * len(model.rates)


# создаём по снимку для каждой зоны в каждый запланированный момент
# None в трёх полях площадок -> состояние парка в этот момент неизвестно
def original_snapshots():
    """Yield every planned zone-time snapshot, including explicit gaps."""
    rng = Random(214)
    for day in range(28):
        weekend = int(day % 7 >= 5)
        for period in range(4):
            for sample in range(8):
                slot = day * 32 + period * 8 + sample
                for zone in range(len(model.rates)):
                    counts = [model.poisson(rate, rng) for rate in model.rates[zone][weekend][period]]
                    if (slot + 13 * zone) % 31 == 0:
                        counts = [None, None, None]
                    yield slot, zone, weekend, period, *counts


# сохраняем снимки в новый CSV без заголовка. Spark сам задаёт имена полей
# path -> путь к файлу. snapshots -> строки, которые нужно записать
def write_snapshots(path, snapshots):
    with path.open('x', encoding='utf-8', newline='') as stream:
        csv.writer(stream).writerows(snapshots)
