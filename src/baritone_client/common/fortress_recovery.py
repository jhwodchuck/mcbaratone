"""Remember stalled routes to spawners and fortress cells across hunts."""

import logging
import math
import time

from ..world_identity import WorldIdentity

logger = logging.getLogger(__name__)

_KEY = "blaze_approach_recovery"
_RETRY_SECONDS = 600
_MAX_TARGETS = 16
_DEATHS_KEY = "blaze_spawner_deaths"
#: Deaths at one spawner within ``DEATH_WINDOW`` that rest it for the window.
#: Live A1 2026-12-16: six deaths at the same open spawner in 22 minutes, and
#: three more after the next helmet, with no blaze rod from any of them.
DEATHS_TO_REST = 2
DEATH_WINDOW = 7200.0


def fortress_cell(position):
    x, y, z = position
    return int(x) // 10, int(y) // 5, int(z) // 10


class BlazeApproachRecovery:
    """Defer a target after two observed stalls within ten minutes."""

    def __init__(self, state, snapshot):
        self.data = None
        self.world = None
        self.targets = {}
        self.deaths = {}
        data = getattr(state, "custom_data", None)
        if not isinstance(data, dict) or snapshot.get("dimension") not in (
            None, "the_nether", "minecraft:the_nether",
        ):
            return
        try:
            observed = WorldIdentity.from_state(snapshot)
        except (TypeError, ValueError):
            return
        bound = getattr(state, "bound_world_identity", None)
        if bound and observed.available and not bound.matches(observed):
            return
        self.world = (bound or observed).stable_hash
        if self.world is None:
            return
        self.data = data
        record = data.get(_KEY)
        if isinstance(record, dict) and record.get("world") == self.world:
            targets = record.get("targets")
            if isinstance(targets, dict):
                now = time.time()
                self.targets = {
                    key: row for key, row in targets.items()
                    if isinstance(row, dict)
                    and type(row.get("stalls")) is int and row["stalls"] in (1, 2)
                    and type(row.get("expires")) in (int, float)
                    and math.isfinite(row["expires"]) and now < row["expires"] <= now + _RETRY_SECONDS
                }
                self._save()
        record = data.get(_DEATHS_KEY)
        if isinstance(record, dict) and record.get("world") == self.world:
            rows = record.get("spawners")
            if isinstance(rows, dict):
                self.deaths = {key: times for key, times in rows.items() if isinstance(times, list)}
        self._prune_deaths()

    def _prune_deaths(self):
        now = time.time()
        kept = {}
        for key, times in self.deaths.items():
            recent = sorted(t for t in times
                            if type(t) in (int, float) and math.isfinite(t) and now - DEATH_WINDOW < t <= now)
            if recent:
                kept[key] = recent[-DEATHS_TO_REST:]
        self.deaths = kept
        if self.data is not None:
            self.data[_DEATHS_KEY] = {"world": self.world, "spawners": dict(list(kept.items())[:_MAX_TARGETS])}

    def record_death(self, position):
        """Remember a death while camping this spawner, across respawns and restarts."""
        if self.data is None:
            return
        self.deaths.setdefault(self._key(position), []).append(time.time())
        self._prune_deaths()
        if self.deadly(position):
            logger.info("Resting blaze spawner %s for %ds after %d deaths there",
                        position, int(DEATH_WINDOW), DEATHS_TO_REST)

    def deadly(self, position):
        """True while this spawner killed the bot ``DEATHS_TO_REST`` times in the window."""
        if self.data is None:
            return False
        self._prune_deaths()
        return len(self.deaths.get(self._key(position), ())) >= DEATHS_TO_REST

    @staticmethod
    def _key(position):
        return ",".join(map(str, position))

    def _active(self):
        if self.targets:
            now = time.time()
            self.targets = {key: row for key, row in self.targets.items() if row["expires"] > now}
        return self.targets

    def _save(self):
        if self.data is not None:
            ordered = sorted(self.targets, key=lambda key: self.targets[key]["expires"], reverse=True)
            self.targets = {key: self.targets[key] for key in ordered[:_MAX_TARGETS]}
            self.data[_KEY] = {"world": self.world, "targets": self.targets}

    def cooling(self, position):
        return self._active().get(self._key(position), {}).get("stalls") == 2

    def blocked_cell(self, position):
        return self.cooling(("cell", *fortress_cell(position)))

    def visit_cell(self, travel_to, client, position):
        # Several bricks in the same small section represent one route.
        # A spawner in that section still gets its own independent approach.
        key = ("cell", *fortress_cell(position))
        reached = travel_to(client, position, radius=4, on_stall=lambda: self.record_stall(key))
        if reached:
            self.verified_approach(key)
        return reached

    def prefer_local_scan(self):
        return any(row["stalls"] == 2 for row in self._active().values())

    def record_stall(self, position):
        if self.data is None:
            return
        key = self._key(position)
        count = min(2, self._active().get(key, {}).get("stalls", 0) + 1)
        self.targets[key] = {"stalls": count, "expires": time.time() + _RETRY_SECONDS}
        self._save()
        if count == 2:
            logger.info("Deferred stalled fortress approach at %s for %ds", position, _RETRY_SECONDS)

    def verified_approach(self, position):
        if self.targets.pop(self._key(position), None) is not None:
            self._save()

    def completed(self):
        if self.targets:
            self.targets.clear()
            self._save()
