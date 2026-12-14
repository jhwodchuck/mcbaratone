"""Briefly set aside failed home access without retiring catalog entries."""

import time


class AccessRefused(RuntimeError):
    def __init__(self, position):
        super().__init__(f"could not open storage at {position}")
        self.position = position


class PlacementRefused(RuntimeError):
    def __init__(self, category):
        super().__init__("could not place or resume the planned warehouse double chest")
        self.category = category


def defer_access(state, exc):
    key = exc.position if isinstance(exc, AccessRefused) else exc.category
    retries = getattr(state, "_storage_access_retries", {})
    retries[key] = time.monotonic() + 1800
    state._storage_access_retries = retries


def unavailable(state):
    now = time.monotonic()
    return {key for key, due in getattr(state, "_storage_access_retries", {}).items() if due > now}
