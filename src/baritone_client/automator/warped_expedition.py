"""A single portal-local scouting trip after repeated empty Overworld watches."""

import math
import time

from ..common import inventory, nether, pearl_combat, pearl_recovery, pearl_shelter, pearl_sites
from ..common import piglin_ward, warped_route as route
from ..common.combat import ensure_alive, heal_if_needed, eat_until_hunger
from ..common.emergency_food import EMERGENCY_FOOD_ITEMS
from ..common.navigation_supervision import _cancel_once
from ..common.combat_loadout import equip_expedition_shield, expedition_shield_status
from ..common.enderman_hunt import PEARL, _enderman_safety_tick
from ..common.food_supply import _base_anchor
from ..common.path_lighting import INTERRUPTS, _read
from ..common.pearl_telemetry import Hunt
from ..common.pearl_watch_guard import guard_watch
from ..common.tasks import PacingHoldRequired
from ..inventory_evidence import inventory_counts, observed_free_slots
from ..observability import emit_diagnostic
from . import pack_upkeep, pearl_armor_kit
from .expedition_observation import expedition_identity

KEY = "warped_expedition"
OVERWORLD = "minecraft:overworld"
SURVEY = "warped_portal_survey"


def _record(stage, reason, **fields):
    emit_diagnostic("warped_expedition", stage=stage, reason=reason, **fields)


def _state(client):
    live = _read(client, "get_state")
    ensure_alive(client, live)
    return live


def _identity(state, live):
    identity = expedition_identity(state, live)
    return identity.stable_hash if identity else None


def _point(live):
    vector = live.get("block_position")
    return pearl_shelter._point([vector.get(k) for k in "xyz"]) if isinstance(vector, dict) else None


def observe_portal(client, state, portal):
    """Piggyback on an ordinary Nether visit. Never cross to survey unknown terrain."""
    try:
        world = _identity(state, _state(client))
        here = route.stationary(client)
        if not world or not here or math.dist(here, portal) > 3:
            return
        state.custom_data.pop(SURVEY, None)
        base = nether._locate_portal_interior(client, portal)
        if not base or pearl_shelter._block(client, base) != route.PORTAL:
            return
        blocks = pearl_shelter._view(client, route.RADIUS + 3)
        if not route.verified_exits(blocks, base):
            _record("survey", "no_level_exit")
            return
        candidates = [p for p, block in blocks.items() if block == "minecraft:warped_nylium"]
        feet = [(x, y + 1, z) for x, y, z in candidates if y == base[1] - 1]
        path = route.choose(client, base, base, feet, saved=pearl_shelter.saved_center(state, warped=True))
        if not path:
            _record("survey", "no_local_pad")
            return
        state.custom_data[SURVEY] = dict(world=world, portal=list(portal), center=list(path[-1]), at=time.time())
        _record("survey", "level_route", target=path[-1])
    except INTERRUPTS:
        raise
    except Exception as exc:
        _record("survey", type(exc).__name__)


def _cross(client, portal, destination, timeout):
    crossed = False
    try:
        crossed = nether.enter_portal(client, portal, target_dimension=destination, timeout=timeout)
        return crossed
    finally:
        if not crossed:
            stop = _cancel_once(client, [False])
            _record("crossing", stop.get("cancel_status"))


def _departure(client, state, live):
    from .phases.nether_prep import NetherAndBlazeHandler

    home, here = _base_anchor(state), _point(live)
    if (not home or not here or not pack_upkeep._at_home(here, home)
            or not pearl_shelter.build_window(live, starting=True)
            or not pearl_shelter._safe(client, here) or pearl_recovery._pending(client)):
        return None
    ow = NetherAndBlazeHandler._persisted_portal(state, "overworld")
    other = NetherAndBlazeHandler._persisted_portal(state, "the_nether")
    if not ow or not other or math.dist(ow, home) > 48 or other[1] <= 32:
        return None
    entry = nether._locate_portal_interior(client, ow)
    if not entry or pearl_shelter._block(client, entry) != route.PORTAL:
        return None
    return entry, other


def _supplied(client):
    raw = _read(client, "get_inventory")
    free = observed_free_slots(raw)
    if free is None or free < 10:
        return False
    counts = inventory_counts(raw)
    return (counts.get("minecraft:flint_and_steel", 0) >= 1
            and sum(counts.get(item, 0) for item in EMERGENCY_FOOD_ITEMS) >= 6
            and sum(counts.get(k, 0) for k in pearl_shelter.MATERIALS) >= 37
            and (counts.get(piglin_ward.WARD, 0) > 0
                 or counts.get(piglin_ward.GOLD, 0) + counts.get(piglin_ward.RAW_GOLD, 0) >= 5))


def _ward_ready(client):
    shield = expedition_shield_status(client)
    return bool(shield and shield[0] and piglin_ward._wearing_ward(client))


def _covered(client, center):
    return pearl_shelter.covered(client, center, warped=True)


def _watch(client, center, hunt, before):
    deadline = time.monotonic() + 120
    next_scan = 0
    with guard_watch(client, center, _covered):
        while time.monotonic() < deadline:
            if not _covered(client, center) or not _ward_ready(client) or not _enderman_safety_tick(client):
                return "safety_stop"
            seen = pearl_combat.scan_targets(client)
            if seen is None:
                return "scan_unavailable"
            nearby, eligible = seen
            if time.monotonic() >= next_scan:
                hunt.record("watch", position=center, reason=f"warped living={len(nearby)} eligible={len(eligible)}")
                next_scan = time.monotonic() + 30
            if eligible:
                target = eligible[0]
                hunt.record("encounter", mob_id=target["id"], distance=target["distance"])
                result = pearl_combat.engage(client, target, center, hunt=hunt, warped=True)
                count = inventory.count_item(client, PEARL)
                hunt.record("engagement", reason=result, pearls=count)
                if result in ("gained", "confirmed_kill"):
                    hunt.record("confirmed_kill", mob_id=target["id"])
                if count > before:
                    hunt.record("pickup", pearls=count)
                    return "pickup"
                if result != "busy":
                    return result
            time.sleep(1)
    return "barren"


def _scout(client, state, trip, hunt, before):
    portal = tuple(trip["portal"])
    origin = route.stationary(client)
    base = nether._locate_portal_interior(client, portal)
    if (not base or not origin or math.dist(base, origin) > 3 or math.dist(portal, base) > 3
            or pearl_shelter._block(client, base) != route.PORTAL or not _ward_ready(client)):
        return "unsafe_arrival"
    saved = pearl_shelter.saved_center(state, warped=True)
    candidates = [tuple(trip["center"])]
    if saved and saved not in candidates:
        candidates.append(saved)
    candidates.extend(pearl_sites.sites(client, origin, set(), warped=True, state=state))
    path = route.choose(client, origin, base, candidates, saved=saved)
    if not path:
        return "no_supported_local_site"
    center = path[-1]
    trip["center"] = list(center)
    state.save_checkpoint(inventory.get_inventory(client))
    if not _enderman_safety_tick(client) or not route.walk(client, path):
        return "approach_stopped"
    if not _ward_ready(client) or not pearl_shelter.prepare(client, state, center, warped=True):
        return "cover_unverified"
    hunt.record("shelter_use", position=center, reason="warped")
    return _watch(client, center, hunt, before)


def _return(client, state, trip):
    live = _state(client)
    if not trip.get("world") or _identity(state, live) != trip["world"]:
        return False
    if live.get("dimension") == route.NETHER:
        trip["outbound"] = False
        if live["food_level"] < 14 or live["health"] < 16:
            eat_until_hunger(client, minimum_food=18)
            heal_if_needed(client, threshold=16)
        portal = pearl_shelter._point(trip.get("portal"))
        here = route.stationary(client)
        if not portal or not here or math.dist(here, portal) > route.RADIUS + 3:
            return False
        base = nether._locate_portal_interior(client, portal)
        if not base or pearl_shelter._block(client, base) != route.PORTAL:
            return False
        if here[1] != base[1]:
            if not route.descend(client, here, pearl_shelter._point(trip.get("center"))):
                return False
            here = route.stationary(client)
            if not here:
                return False
        if pearl_shelter._block(client, here) == route.PORTAL:
            if not route.step_out(client, here, base):
                return False
            here = route.stationary(client)
        if not here or pearl_shelter._block(client, here) == route.PORTAL:
            return False
        time.sleep(2)
        blocks = pearl_shelter._view(client, route.RADIUS + 3)
        path = route.path(blocks, base, here, base)
        if len(path) < 2 or (len(path) > 2 and not route.walk(client, path[:0:-1])):
            return False
        if route.stationary(client) != path[1]:
            return False
        with pearl_combat._loot_guard(client, True):
            if not _cross(client, base, OVERWORLD, 35):
                return False
        live = _state(client)
    if (live.get("dimension") != OVERWORLD or _identity(state, live) != trip["world"]
            or live.get("is_on_ground") is not True or live.get("is_pathing") is not False
            or live.get("path_calculating") is not False):
        return False
    entry, here = pearl_shelter._point(trip.get("entry")), _point(live)
    if trip.get("outbound") and here and pearl_shelter._block(client, here) == route.PORTAL:
        return False
    if not trip.get("outbound") and entry and (
            not here or (math.dist(here, entry) > 6 and not pack_upkeep._at_home(here, _base_anchor(state)))):
        return False
    trip["active"] = False
    piglin_ward.preserve_returned_ward(client)
    return True


def resume(client, state):
    """An interruption can only resume the return, never start another hunt."""
    trip = state.custom_data.get(KEY)
    if not isinstance(trip, dict) or trip.get("active") is not True:
        return
    returned = _return(client, state, trip)
    _record("recovery", "returned" if returned else "return_pending", returned=returned)
    raise PacingHoldRequired("warped expedition return recheck")


def attempt(client, state, resources, target):
    """Return False only if ordinary Overworld work can proceed without a transition."""
    scout = state.custom_data.get("pearl_scout", {})
    empty = scout.get("empty_watches", 0) if isinstance(scout, dict) else 0
    if type(empty) is not int or empty < 2:
        return False
    prior = state.custom_data.get(KEY, {})
    if not isinstance(prior, dict) or prior.get("active"):
        return False
    now = time.time()
    retry = prior.get("retry_at", 0)
    if type(retry) not in (float, int) or retry > now:
        return False
    live = _state(client)
    world = _identity(state, live)
    if not world or live.get("dimension") != OVERWORLD:
        return False
    survey = state.custom_data.get(SURVEY)
    if not isinstance(survey, dict) or survey.get("world") != world:
        return False
    when, center = survey.get("at"), pearl_shelter._point(survey.get("center"))
    if not center or type(when) not in (int, float) or not 0 <= now - when < 86400:
        return False
    pair = _departure(client, state, live)
    if not pair:
        return False
    entry, portal = pair
    if survey.get("portal") != list(portal) or math.dist(center, portal) > route.RADIUS:
        return False
    trip = dict(world=world, portal=list(portal), center=list(center), retry_at=now + 1800)
    state.custom_data[KEY] = trip
    if not _supplied(client) or pearl_armor_kit.gaps(client) != {}:
        _record("prepare", "kit_short", retry_at=trip["retry_at"])
        return False
    if not piglin_ward._wearing_ward(client) and not piglin_ward._fresh_carried(client):
        piglin_ward.stock_ward(client, state)
    if (not piglin_ward.put_on_ward(client, state, provision=False)
            or not (_ward_ready(client) or (equip_expedition_shield(client) and _ward_ready(client)))):
        piglin_ward.preserve_returned_ward(client)
        _record("prepare", "ward_unavailable", retry_at=trip["retry_at"])
        raise PacingHoldRequired("recheck pearl expedition kit")
    live = _state(client)
    if (_identity(state, live) != world or _departure(client, state, live) != pair
            or live["health"] < 18 or live["food_level"] < 18 or not _supplied(client)):
        piglin_ward.preserve_returned_ward(client)
        raise PacingHoldRequired("recheck portal approach")
    before = inventory.count_item(client, PEARL)
    trip.update(active=True, outbound=True, entry=list(entry), before=before, retry_at=now + 7200)
    resources.refresh_inventory()
    state.save_checkpoint(resources.get_summary()["inventory"])
    _record("departure", "two_empty_watches", portal=portal, before=before)
    with pearl_shelter.movement_guard(client):
        entered = _cross(client, entry, route.NETHER, 60)
    if not entered:
        raise PacingHoldRequired("verify portal transition before further travel")
    live = _state(client)
    if live.get("dimension") != route.NETHER or _identity(state, live) != world:
        raise PacingHoldRequired("unverified portal transition")
    trip["outbound"] = False
    hunt = Hunt(client, target, before)
    try:
        reason = _scout(client, state, trip, hunt, before)
        after = inventory.count_item(client, PEARL)
    except INTERRUPTS as exc:
        hunt.finish(None, type(exc).__name__)
        raise
    except Exception as exc:
        hunt.finish(None, type(exc).__name__)
        reason, after = "survey_error", None
    hunt.finish(after, reason)
    if reason == "no_supported_local_site":
        state.custom_data.pop(SURVEY, None)
    returned = _return(client, state, trip)
    if returned:
        after = inventory.count_item(client, PEARL)
    _record("return", reason, before=before, after=after, returned=returned, portal=portal)
    if not returned:
        raise PacingHoldRequired("warped return requires verification")
    if after is not None and after > before:
        scout.update(empty_watches=0, dry=0)
    return True
