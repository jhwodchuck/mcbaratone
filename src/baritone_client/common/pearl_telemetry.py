"""One Enderman hunt, correlated without extra bridge reads."""

from collections import Counter
import time
from uuid import uuid4

from ..observability import emit_diagnostic


COUNTERS = {
    "encounter": "encounters",
    "confirmed_kill": "confirmed_kills",
    "shelter_use": "shelter_uses",
    "navigation_stall": "navigation_stalls",
}
_ACTION_FIELDS = {"reason", "distance", "mob_id", "position", "pearls", "health", "success"}


def _count(value):
    return value if type(value) is int and value >= 0 else None


class Hunt:
    """Count explicit observations only. A disappeared target is not proof of a kill."""

    def __init__(self, client, target, initial):
        self.started = time.monotonic()
        self.hunt_id = uuid4().hex
        self.initial = _count(initial)
        self.target = _count(target)
        self.counts = Counter()
        self.finished = False
        emit_diagnostic("pearl_hunt_start", hunt_id=self.hunt_id, target=self.target, initial=self.initial)

    def _elapsed(self):
        return round(max(0.0, time.monotonic() - self.started), 3)

    def record(self, action, **fields):
        if self.finished:
            return
        if action in COUNTERS and (action == "navigation_stall" or fields.get("success") is not False):
            self.counts[action] += 1
        emit_diagnostic("pearl_hunt_action", hunt_id=self.hunt_id, action=action,
                        elapsed_s=self._elapsed(), **{k: v for k, v in fields.items() if k in _ACTION_FIELDS})

    def finish(self, final, reason):
        if self.finished:
            return
        self.finished = True
        final = _count(final)
        gained = None if self.initial is None or final is None else max(0, final - self.initial)
        emit_diagnostic("pearl_hunt_end", hunt_id=self.hunt_id, target=self.target, initial=self.initial,
                        final=final, gained=gained, elapsed_s=self._elapsed(), reason=reason,
                        **{field: self.counts[action] for action, field in COUNTERS.items()})
