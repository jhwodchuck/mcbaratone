"""Spread the existing lighting budget along a saved descent."""

from math import gcd
import time

from . import path_lighting
from .path_traffic import PathTraffic, observe_walk, walking_cell

CHECKS = 8
ROUND_KEY = "tunnel_light_round"


def _sections(steps, phase):
    """Sample one arrival per section, rotating through every offset over trips."""
    count = min(steps, CHECKS)
    for section in range(count):
        start = section * steps // count
        end = (section + 1) * steps // count
        size = end - start
        # Spread the first passes by several blocks. A coprime stride
        # eventually checks every step even after old coverage expires.
        stride = min(path_lighting.RADIUS, size)
        while gcd(stride, size) != 1:
            stride -= 1
        offset = phase * stride % size
        if section == count - 1:
            offset = size - 1 - offset
        yield start + 1 + offset, end


def record_passage(miner, arrival, returning):
    """Observe every passage, but never spend lighting time on a retreat."""
    client = miner.client
    observe_walk(client, arrival)
    checks = miner.stats.path_light_checks
    traffic = getattr(client, "_path_traffic", None)
    if (returning or sum(checks.values()) >= CHECKS or time.monotonic() >= miner.deadline
            or not isinstance(traffic, PathTraffic)):
        return

    route = getattr(miner, "saved_route", ())
    previous = None
    if len(route) > 1:
        here = walking_cell(arrival)
        if here is None or here not in route[1:]:
            return
        if not hasattr(miner, "_light_windows"):
            saved = traffic.state.custom_data
            phase = saved.get(ROUND_KEY)
            if type(phase) is not int or not 0 <= phase < 1_000_000:
                phase = 0
            saved[ROUND_KEY] = (phase + 1) % 1_000_000
            miner._light_windows = list(_sections(len(route) - 1, phase))
        index = route.index(here, 1)
        # If the preferred cell was just checked or the scan cooldown is
        # active, try the next arrival in this section without extra reads.
        window = next((w for w in miner._light_windows if w[0] <= index <= w[1]), None)
        if window is None:
            return
        previous = route[index - 1]

    result = path_lighting.check_path_light(client, arrival, previous=previous)
    if result:
        if previous is not None:
            miner._light_windows.remove(window)
        checks[result] = checks.get(result, 0) + 1
        if result == "placed":
            miner.stats.torches += 1
