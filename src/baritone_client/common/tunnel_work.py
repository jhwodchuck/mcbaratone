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


@contextmanager
def dig_controls(miner, origin):
    """Own only the short equip/dispatch sequence, never the break wait."""
    from .tunnel_miner import MineAbort

    # Routine safety scans also own the controls briefly. Let those finish,
    # but never queue a stale dig behind a prolonged intervention.
    for attempt in range(9):
        if attempt:
            time.sleep(0.1)
        with exclusive_combat_action(miner.client, blocking=False) as acquired:
            if acquired:
                verify_stand(miner, origin)
                yield
                return
    raise MineAbort("tunnel dig controls busy")
