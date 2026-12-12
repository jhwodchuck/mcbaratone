"""Keep a long, physically advancing mine trip recoverable across restarts."""

import time


def checkpoint_progress(client, state, record, *, interval=60.0):
    """Checkpoint verified travel periodically, without crediting production."""
    from ..common.inventory import get_inventory

    last = time.monotonic()

    def save(trail):
        nonlocal last
        now = time.monotonic()
        writer = getattr(state, "save_checkpoint", None)
        if now - last < interval or not callable(writer):
            return
        from ..common.tunnel_miner import saved_route

        record["spine"] = saved_route(trail)
        writer(get_inventory(client))
        last = now

    return save
