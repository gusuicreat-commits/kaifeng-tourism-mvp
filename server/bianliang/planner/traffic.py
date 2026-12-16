"""总纲第 4 节：按出发时刻给车程留余量，19 点前逐分钟收回。"""

PEAK_START = 17 * 60
PEAK_END = 19 * 60


def peak_extra(extra_max: int, departure: int) -> int:
    if PEAK_START <= departure < PEAK_END:
        return min(extra_max, PEAK_END - departure)
    return 0
