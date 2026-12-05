"""Reproducible demonstration of fleet redistribution (simulated inputs)."""
from collections import defaultdict
from math import exp
from random import Random

# Axes: place, type of day (weekday / weekend), time window, site (W / C / E).
rates = (
    (((2.2, 3.2, .7), (1.8, 2.7, 1.5), (.9, 2.2, 2.6), (1.3, 2.4, 1.8)),
     ((1.1, 2.0, .5), (1.8, 3.0, 1.1), (1.9, 3.0, 1.4), (1.3, 2.4, 1.1))),
    (((.8, 1.4, .2), (1.1, 1.6, .6), (.2, .7, 2.3), (.3, .8, 1.5)),
     ((.7, 1.2, .4), (1.0, 1.2, .8), (.8, 1.3, 1.1), (.5, .8, .8))),
    (((.4, 1.0, .4), (.8, 1.1, .7), (.6, 1.0, 1.2), (.5, .8, .9)),
     ((.5, 1.0, .5), (1.1, 1.7, 1.3), (1.8, 2.4, .4), (.8, 1.6, .4))),
)
x_site = (-200, 0, 200)
radii = (150, 300, 500)


def poisson(rate, rng):
    product, count = rng.random(), 0
    while product > exp(-rate):
        product *= rng.random()
        count += 1
    return count


def allocate(n):
    result = n.copy()
    for target, donor in ((0, 2), (2, 0)):
        if n[target] == 0 and n[1] == 0 and n[donor] >= 2:
            result[target] += 1
            result[donor] -= 1
            break
    assert sum(result) == sum(n) and min(result) >= 0
    return result


def experiment():
    rng = Random(214)
    totals = defaultdict(lambda: [0, 0, 0, 0])
    moved = defaultdict(int)
    for day in range(28):
        weekend = int(day % 7 >= 5)
        for window in range(4):
            for sample in range(8):
                for zone in range(3):
                    sites = rates[zone][weekend][window]
                    n = [poisson(mu, rng) for mu in sites]
                    t = day * 32 + window * 8 + sample
                    if (t + 13 * zone) % 31 == 0:
                        continue
                    other = allocate(n)
                    moved[zone] += n != other
                    for r in radii:
                        key = zone, weekend, window, r
                        for x in (-200, 200):
                            mask = [(a - x)**2 + 80**2 <= r*r for a in x_site]
                            near = sum(v * ok for v, ok in zip(n, mask))
                            after = sum(v * ok for v, ok in zip(other, mask))
                            stat = totals[key]
                            stat[0] += 1
                            stat[1] += near > 0
                            stat[2] += after > 0
                            stat[3] += near
    return dict(totals), dict(moved)


if __name__ == '__main__':
    totals, moved = experiment()
    for radius in radii:
        for zone in range(3):
            rows = [v for k, v in totals.items()
                    if k[0] == zone and k[3] == radius]
            N, B, A, S = map(sum, zip(*rows))
            print(radius, zone, N, B, A, S, round(B / N * 100, 3),
                  round(A / N * 100, 3), round((A - B) / N * 100, 3))
    for k, (N, B, A, S) in sorted(totals.items()):
        if k[-1] == 300:
            print(k, N, B, A, round(B / N * 100, 3),
                  round(A / N * 100, 3), round((A - B) / N * 100, 3))
    print(moved)
