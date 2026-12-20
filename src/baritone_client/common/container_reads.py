"""Deciding what a block read at a catalogued container coordinate proves.

The bridge answers ``get_block`` for any coordinate in a chunk the client has
not loaded with ``minecraft:void_air``, and with an empty id when the read
itself failed. Neither says anything about whether a container is still there.

Treating those as "absent" is destructive and effectively irreversible:
``StorageCatalog.mark_missing`` retires the entry, and ``list_containers``,
``find_item`` and ``item_count`` all filter ``status!='missing'``, so nothing
ever re-probes a coordinate once it has been written off.

Measured on A1Bot 2026-08-16: 29 of 49 catalogued containers had been retired,
13 through this path, including (-351, 79, 95) which the same bot had opened
successfully an hour earlier. With its nearby storage erased it set out on a
~400 block walk to a spawn-era chest to unload a full inventory, and
FOOD_AND_IRON made no progress for hours.

The same rule is applied to terrain in ``terraform_verify`` and to portals in
``nether``; this module is the storage-side statement of it.
"""

from __future__ import annotations

import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Optional, Tuple


_UNREADABLE_BLOCK_IDS = frozenset({"", "minecraft:void_air"})


_access_attempt = ContextVar("storage_access_attempt", default=None)


@contextmanager
def observe_access():
    """Scope container outcomes to one synchronous attempt, never stale history."""
    observations = []
    token = _access_attempt.set(observations)
    try:
        yield observations
    finally:
        _access_attempt.reset(token)

# Every block the storage catalog is allowed to register. Testing for "chest"
# alone rejected the barrels the catalog happily stores, so a bot would walk to
# a verified barrel, decide the chest was missing, and walk to the next entry.
_STORAGE_CONTAINER_TOKENS = ("chest", "barrel", "shulker_box")


def is_storage_container(block_id: Any) -> bool:
    """Return whether a live block id is a container the catalog tracks."""
    value = str(block_id or "")
    return any(token in value for token in _STORAGE_CONTAINER_TOKENS)


def classify_container_read(block_id: Any) -> str:
    """Classify a live block read taken at a catalogued container coordinate.

    Returns ``"container"``, ``"absent"`` or ``"unknown"``. Only ``"absent"``
    may be acted on destructively -- ``"unknown"`` means the chunk was never
    loaded, so the coordinate has not actually been observed at all.
    """
    value = str(block_id or "")
    if value in _UNREADABLE_BLOCK_IDS:
        return "unknown"
    return "container" if is_storage_container(value) else "absent"


def resolve_container_block(
    client: Any, position: Tuple[int, int, int]
) -> Optional[str]:
    """Return a block id at a catalogued coordinate that is safe to judge.

    Reads the coordinate, and when the read proves nothing -- the chunk is not
    loaded -- paths close enough to load it and reads again. Returns ``None``
    when the chunk could never be reached, in which case the caller must
    abandon the attempt rather than the catalog entry, because it still has no
    evidence either way. Long returns can legitimately exceed one navigation
    timeout, so ``load_storage_chunk`` issues bounded legs while each leg makes
    progress; that avoids both abandoning a real distant base and waiting
    forever on an unreachable one.
    """
    from .chest_pairs import _data
    from .navigation import goto, _UnsafeNavigationTelemetry, _verified_navigation_state
    from .storage_safety import load_storage_chunk, storage_travel_safe

    x, y, z = (int(axis) for axis in position)
    read = client.transport.dispatch("get_block", {"x": x, "y": y, "z": z})
    block = read.get("id", "")
    if classify_container_read(block) != "unknown":
        return block
    # Even recovery access only permits a nearby interaction, never a trip
    # to load an unobserved destination while hurt, starving, or already moving.
    try:
        live = _verified_navigation_state(_data(client.transport.dispatch("get_state", {})))
    except (_UnsafeNavigationTelemetry, ValueError, TypeError, OverflowError):
        return None
    if live.get("is_pathing") is not False or not storage_travel_safe(live):
        return None
    print(f"STORAGE: loading saved chest chunk at {(x, y, z)}")
    if not load_storage_chunk(client, (x, y, z), goto):
        print("STORAGE: could not reach saved chest chunk")
        return None
    return client.transport.dispatch("get_block", {"x": x, "y": y, "z": z}).get(
        "id", ""
    )


def forget_missing_container(
    client: Any, position, state=None, *, block_id: Any = None
) -> None:
    """Retire a catalogued coordinate that genuinely no longer holds a container.

    Without this the entry is offered again on the very next pass, so a bot
    walks 15-38m to a phantom chest, finds nothing, walks to the next one and
    round again -- and because the catalog is shared, every bot in the fleet
    repeats the same tour. Live 2026-08-01 all four bots were doing exactly
    that: mostly stationary, a handful of log lines per minute, no work done.

    ``block_id`` is the read that motivated the call. When it proves nothing
    the entry is left intact; see the module docstring for what that cost.
    """
    if block_id is not None and classify_container_read(block_id) == "unknown":
        print(
            f"STORAGE: keeping catalogued container at {tuple(position)}; "
            "chunk is not loaded so its absence is unproven"
        )
        return
    try:
        from .storage_catalog import catalog_for

        dimension = client.transport.dispatch("get_state", {}).get(
            "dimension", "minecraft:overworld"
        )
        catalog_for(client, state).mark_missing(
            tuple(int(axis) for axis in position),
            dimension=str(dimension),
            observed_block_id=block_id,
        )
        print(f"STORAGE: forgetting missing container at {tuple(position)}")
    except Exception as exc:
        print(f"STORAGE: missing-container catalog update deferred ({exc})")


#: Only incidental ground cover can be cleared for storage interaction.
#: Terrain and workstations may be shelter, a floor, or another owner's build.
#: Their presence requires another access route, never automatic demolition.
CLEARABLE_OCCLUDERS = frozenset(
    "minecraft:" + name
    for name in (
        "snow", "short_grass", "tall_grass", "fern",
        "large_fern", "dead_bush", "vine", "leaf_litter",
    )
)


def is_clearable_occluder(block: str) -> bool:
    return block in CLEARABLE_OCCLUDERS


def clear_occluded_container_face(
    client: Any, position: Tuple[int, int, int], _block_id: str = ""
) -> None:
    """Clear incidental cover while preserving structural container surrounds."""
    cx, cy, cz = (int(axis) for axis in position)
    try:
        state = client.transport.dispatch("get_state", {})
        data = state.get("data", state)
        player = data.get("block_position") or data.get("position", {})
        px = int(round(float(player["x"])))
        pz = int(round(float(player["z"])))
    except (KeyError, TypeError, ValueError):
        print("STORAGE: could not read position to clear an occluded chest face")
        return

    dx = 0 if cx == px else (1 if px < cx else -1)
    dz = 0 if cz == pz else (1 if pz < cz else -1)
    candidates = []
    if dx:
        candidates.extend(((cx - dx, cy, cz), (cx - dx, cy + 1, cz)))
    if dz:
        candidates.extend(((cx, cy, cz - dz), (cx, cy + 1, cz - dz)))
    candidates.append((cx, cy + 1, cz))

    for bx, by, bz in candidates:
        try:
            block = client.transport.dispatch(
                "get_block", {"x": bx, "y": by, "z": bz}
            ).get("id", "")
        except Exception:
            continue
        if block in {"", "minecraft:air", "minecraft:cave_air", "minecraft:void_air"}:
            continue
        if is_storage_container(block):
            continue
        if not is_clearable_occluder(block):
            print(
                f"STORAGE: chest at {(cx, cy, cz)} face {(bx, by, bz)} is "
                f"beside {block}; leaving it (not a clearable occluder)"
            )
            continue
        print(
            f"STORAGE: chest at {(cx, cy, cz)} face {(bx, by, bz)} is "
            f"occluded by {block}; clearing it"
        )
        try:
            client.transport.dispatch(
                "look_at", {"x": bx + 0.5, "y": by + 0.5, "z": bz + 0.5}
            )
            client.transport.dispatch("break_block", {"x": bx, "y": by, "z": bz})
        except Exception as exc:
            print(f"STORAGE: could not clear occluded chest face: {exc}")
        deadline = time.time() + 6.0
        while time.time() < deadline:
            time.sleep(0.4)
            try:
                after = client.transport.dispatch(
                    "get_block", {"x": bx, "y": by, "z": bz}
                ).get("id", "")
            except Exception:
                after = ""
            if after in {"", "minecraft:air", "minecraft:cave_air", "minecraft:void_air"}:
                break


_OPEN_AIR = {"minecraft:air", "minecraft:cave_air"}
_FULL_SUPPORT = {
    "furnace", "blast_furnace", "smoker", "crafting_table", "stone", "smooth_stone",
    "cobblestone", "mossy_cobblestone", "stone_bricks", "bricks", "dirt", "grass_block",
    "coarse_dirt", "andesite", "polished_andesite", "diorite", "granite", "deepslate", "cobbled_deepslate",
    "deepslate_bricks", "sandstone", "sand", "gravel", "netherrack", "tuff", "obsidian",
}


def _stand_block(client, x, y, z):
    from .chest_pairs import _data
    from ..core.exceptions import CommandError, TransportError

    try:
        raw = client.transport.dispatch("get_block", {"x": x, "y": y, "z": z})
        data = _data(raw)
        if raw.get("loaded") is False or data.get("loaded") is False:
            return ""
        return str(data.get("id") or "")
    except (CommandError, TransportError, ValueError):
        return ""


def _safe_stand(client, stand):
    x, y, z = stand
    floor = _stand_block(client, x, y - 1, z)
    if not floor.startswith("minecraft:"):
        return False
    kind = floor.split(":", 1)[1]
    return ((kind in _FULL_SUPPORT or kind.endswith(("_planks", "_log", "_wood", "_concrete")))
            and _stand_block(client, x, y, z) in _OPEN_AIR
            and _stand_block(client, x, y + 1, z) in _OPEN_AIR)


def _stand_candidates(client, position):
    x, y, z = position
    sides = ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1))
    for level in (y, y + 1):
        # An elevated interaction needs an unobstructed line to the lid.
        if level > y and _stand_block(client, x, level, z) not in _OPEN_AIR:
            return
        for sx, sz in sides:
            stand = (sx, level, sz)
            if _safe_stand(client, stand):
                yield stand


def _walk_to_stand(client, stand, distance):
    from .home_surface import HOME_FLOOR_MARGIN, home_route_floor
    from .navigation import goto
    from .storage_safety import storage_travel_must_abort

    def safe(state):
        if storage_travel_must_abort(state):
            client._storage_survival_abort = True
            return False
        return True

    # Force the supervised route's no-break policy even without a bound home.
    # A short interaction failure must never trigger underground excavation.
    prior = getattr(client, "_protected_surface_work", None)
    egress = getattr(client, "_below_home_egress_after", 0.0)
    x, y, z = stand
    prior_guard = home_route_floor(client, x, y, z)
    floor = y - HOME_FLOOR_MARGIN
    client._protected_surface_work = (x, max(floor, prior_guard[1]) if prior_guard else floor, z)
    client._below_home_egress_after = math.inf
    try:
        client._last_navigation_outcome = None
        client._last_navigation_survival_abort = False
        timeout = min(60, max(10, math.ceil(distance / 3) + 5))
        return goto(client, *stand, timeout=timeout, check_interval=0.25, tolerance=0.5, route_guard=safe)
    finally:
        client._protected_surface_work = prior
        client._below_home_egress_after = egress


def remember_access(client, position, verified):
    """Only rank freshly validated stands. Never replay a failed interaction."""
    attempt = getattr(client, "_container_stand", None)
    if not isinstance(attempt, tuple) or attempt[0] != tuple(position):
        return
    client._container_stand = None
    history = getattr(client, "_container_access", None)
    if not isinstance(history, dict):
        history = client._container_access = {}
    target, stand = attempt
    history.pop(target, None)
    history[target] = (stand, verified)
    if len(history) > 128:
        history.pop(next(iter(history)))


def approach_container(client, position, *, allow_recovery_access=False) -> bool:
    """Find a safe adjacent stand without cutting through a compact base."""
    from .chest_pairs import _data
    from .navigation import _UnsafeNavigationTelemetry, _verified_navigation_state
    from .storage_safety import storage_distance, storage_travel_must_abort, storage_travel_safe
    from ..core.exceptions import CommandError, TransportError

    def read():
        return _data(client.transport.dispatch("get_state", {}))

    def ready(stand):
        # Keep only the selected cell until a verified screen proves access.
        client._container_stand = (tuple(position), stand)
        return True

    def standing(state):
        pos = state.get("block_position") or state.get("position")
        return tuple(math.floor(float(pos[axis])) for axis in "xyz") if pos else None

    try:
        client._container_stand = None
        state = _verified_navigation_state(read())
        if state.get("is_pathing") is not False:
            return False
        here = standing(state)
        nearby = (here is not None and abs(here[1] - position[1]) <= 2
                  and storage_distance(state, position) <= 4.5)
        if not storage_travel_safe(state):
            return allow_recovery_access and nearby
        if here is None:
            return False
        candidates = list(_stand_candidates(client, position))
        if not candidates:
            return nearby
        history = getattr(client, "_container_access", {})
        prior, verified = history.get(tuple(position), (None, False)) if isinstance(history, dict) else (None, False)
        if not verified and prior in candidates and len(candidates) > 1:
            candidates.remove(prior)
        candidates.sort(key=lambda stand: (stand != prior, stand != here, stand[1], math.dist(here, stand)))
        if candidates[0] == here:
            return ready(here)
        for stand in candidates[:2]:
            arrived = _walk_to_stand(client, stand, math.dist(here, stand))
            after = _verified_navigation_state(read())
            if (after.get("is_pathing") is not False or storage_travel_must_abort(after)
                    or getattr(client, "_storage_survival_abort", False)
                    or getattr(client, "_last_navigation_survival_abort", False)):
                return False
            if arrived:
                x, y, z = position
                return (standing(after) == stand and _safe_stand(client, stand)
                        and (stand[1] == y or _stand_block(client, x, y + 1, z) in _OPEN_AIR)
                        and ready(stand))
            if getattr(client, "_last_navigation_outcome", None) not in ("stalled", "timeout"):
                return False
    except (KeyError, TypeError, ValueError, OverflowError, _UnsafeNavigationTelemetry, CommandError, TransportError):
        return False
    return False


def open_verified_container(
    client: Any,
    position: Tuple[int, int, int],
    *,
    attempts: int,
    allow_recovery_access: bool,
) -> Optional[dict]:
    """Approach and open a container, returning only a verified screen."""
    from . import harness_ops
    from .chest_pairs import chest_partner, complete_screen
    from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..observability import emit_diagnostic

    started = time.monotonic()

    def report(outcome):
        observations = _access_attempt.get()
        if observations is not None:
            observations.append((original, outcome))
        selected = getattr(client, "_container_stand", None)
        if outcome in ("open_refused", "screen_not_verified", "screen_verified", "partner_verified"):
            remember_access(client, target, outcome in ("screen_verified", "partner_verified"))
        emit_diagnostic("storage_access", chest=position, outcome=outcome,
                   access_stand=selected[1] if isinstance(selected, tuple) else None,
                   recovery_allowed=allow_recovery_access,
                   duration_ms=round((time.monotonic() - started) * 1000))

    def verify(screen):
        data = complete_screen(screen, 54 if alternate else None)
        if alternate and chest_partner(client, original) != target:
            raise ValueError("double chest changed during access")
        sync_id = data.get("sync_id", screen.get("sync_id"))
        if type(sync_id) is not int or sync_id <= 0:
            raise ValueError("missing or invalid container sync ID")

    original = tuple(int(axis) for axis in position)
    target = original
    # Select before walking. A refused route or uncertain click must never
    # trigger a second attempt, even if another half is within reach.
    partner = None if allow_recovery_access else chest_partner(client, original)
    if (partner
            and not next(_stand_candidates(client, original), None)
            and next(_stand_candidates(client, partner), None)):
        target = partner
    alternate = target != original
    cx, cy, cz = target
    if not approach_container(client, target, allow_recovery_access=allow_recovery_access):
        report("approach_refused")
        return None
    # A pre-travel sighting does not establish what is there after arrival.
    if (not is_storage_container(_stand_block(client, cx, cy, cz))
            or (alternate and chest_partner(client, original) != target)):
        report("target_unverified")
        return None

    if harness_ops.available():
        try:
            if not harness_ops.open_container(
                client, (cx, cy, cz), timeout=4.0, attempts=1,
                allow_recovery_access=allow_recovery_access, allow_reposition=False,
            ):
                report("open_refused")
                return None
            screen = client.transport.dispatch("get_screen", {})
            verify(screen)
            report("partner_verified" if alternate else "screen_verified")
            return screen
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            report("open_or_screen_error")
            harness_ops.close_container(client)
            print(f"STORAGE: verified chest opener failed ({exc})")
            return None

    # The legacy attempts argument cannot authorize replaying an uncertain
    # interaction. Poll for its result, never send a second interaction.
    try:
        client.transport.dispatch(
            "look_at", {"x": cx + 0.5, "y": cy + 0.5, "z": cz + 0.5}
        )
        time.sleep(0.2)
        client.transport.dispatch("interact_block", {"x": cx, "y": cy, "z": cz})
        for _ in range(20):
            screen = client.transport.dispatch("get_screen", {})
            try:
                verify(screen)
            except ValueError:
                time.sleep(0.1)
                continue
            report("partner_verified" if alternate else "screen_verified")
            return screen
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"STORAGE: native container open failed ({exc})")
    harness_ops.close_container(client)
    report("screen_not_verified")
    return None
