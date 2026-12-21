"""Transport-scoped mining context shared with the background safety thread."""

import time
from contextlib import contextmanager
from functools import wraps
from threading import Lock

from .combat_action import exclusive_combat_action


_MARKER = "_mcbaratone_tunnel_work"
_MARKER_LOCK = Lock()


def active(client):
    """Whether a foreground miner is working on this input session."""
    return getattr(getattr(client, "transport", None), _MARKER, None) is True


@contextmanager
def working(client):
    """Publish mining activity without locking out safety between commands."""
    from .tunnel_miner import MineAbort

    transport = client.transport
    with _MARKER_LOCK:
        if active(client):
            raise MineAbort("another tunnel miner is active")
        setattr(transport, _MARKER, True)
    try:
        yield
    finally:
        with _MARKER_LOCK:
            delattr(transport, _MARKER)


def supervised(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with working(self.client):
            return method(self, *args, **kwargs)

    return wrapped


def verify_stand(miner, origin):
    """A defense may have moved us while a previous dig was pending."""
    from .tunnel_miner import ABORT_HEALTH, MineAbort

    live = miner.state()
    if live["is_dead"] or float(live["health"]) <= 0:
        raise MineAbort("died")
    if float(live["health"]) < ABORT_HEALTH:
        raise MineAbort("health low")
    if (live["cell"] != origin or live["dimension"] != "minecraft:overworld"
            or live.get("is_pathing") is not False or live.get("path_calculating", False) is not False):
        raise MineAbort("tunnel dig interrupted by movement")

    return live


def _resume(miner, origin):
    """Reject stale work after a delayed acquisition without fighting under the lock."""
    from .tunnel_miner import MineAbort

    live = verify_stand(miner, origin)
    if (live.get("is_on_ground") is not True or live.get("fall_distance") != 0
            or any(live.get(key) is not False for key in (
                "is_using_item", "on_fire", "eyes_in_water", "has_gui", "path_calculating"))):
        raise MineAbort("tunnel dig stand unsafe after wait")
    if miner.hostiles(live):
        raise MineAbort("hostile mob")
    if time.monotonic() >= miner.deadline:
        raise MineAbort("time")


@contextmanager
def dig_controls(miner, origin):
    """Yield whether the caller must recheck its target after contention."""
    from ..observability import emit_diagnostic
    from .tunnel_miner import MineAbort

    # A supervised mining pass may overlap a whole meal. Never take the
    # controls from safety, extend the trip or queue behind a long fight.
    start = time.monotonic()
    supervised_work = active(miner.client)
    stop = min(start + 8, miner.deadline)

    def report(outcome, reason, attempts):
        emit_diagnostic("tunnel_dig_controls", position=origin, reason=reason, outcome=outcome,
                        duration_ms=round((time.monotonic() - start) * 1000), attempts=attempts)

    attempts = 0
    contended = False
    try:
        for attempt in range(81 if supervised_work else 9):
            if attempt:
                remaining = stop - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.1, remaining))
                if time.monotonic() >= stop:
                    break
            attempts += 1
            with exclusive_combat_action(miner.client, blocking=False) as acquired:
                if acquired:
                    if attempt and supervised_work:
                        _resume(miner, origin)
                    else:
                        verify_stand(miner, origin)
                    if attempt:
                        report("acquired", "controls_available", attempts)
                    yield bool(attempt)
                    return
            if not attempt:
                contended = True
                report("waiting", "controls_busy", attempts)
        raise MineAbort("time" if time.monotonic() >= miner.deadline else "tunnel dig controls busy")
    except MineAbort as exc:
        if contended:
            report("aborted", exc.reason, attempts)
        raise
