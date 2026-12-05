import csv
from random import Random

from experiment import poisson, rates


FIELDS = ('slot', 'zone', 'weekend', 'period', 'west', 'center', 'east')
SNAPSHOT_COUNT = 28 * 4 * 8 * len(rates)


def original_snapshots():
    """Yield every planned zone-time snapshot, including explicit gaps."""
    rng = Random(214)
    for day in range(28):
        weekend = int(day % 7 >= 5)
        for period in range(4):
            for sample in range(8):
                slot = day * 32 + period * 8 + sample
                for zone in range(len(rates)):
                    counts = [poisson(rate, rng) for rate in rates[zone][weekend][period]]
                    if (slot + 13 * zone) % 31 == 0:
                        counts = [None, None, None]
                    yield slot, zone, weekend, period, *counts


def write_snapshots(path, snapshots):
    with path.open('x', encoding='utf-8', newline='') as stream:
        csv.writer(stream).writerows(snapshots)
