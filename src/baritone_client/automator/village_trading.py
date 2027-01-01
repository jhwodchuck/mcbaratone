"""Daylight supply runs to observed villages during an Ender pearl shortage."""

import math
import time

from ..common import crafting, inventory, merchant_visit as merchant, navigation, pearl_market as market
from ..common import pearl_recovery, pearl_shelter, surface_recovery, water_hazards
from ..common.combat import eat_until_hunger, ensure_alive
from ..common.combat_action import exclusive_combat_action
from ..common.container_reads import observe_access
from ..common.container_transfer import withdraw_bounded_items
from ..common.food_supply import _base_anchor
from ..common.health_recovery import recover_health
from ..common.path_lighting import INTERRUPTS, _read
from ..common.tasks import PacingHoldRequired, SurvivalRecoveryRequired
from ..common.tunnel_travel_defense import _finite_vector
from ..observability import emit_diagnostic
from . import (mining_storage, pack_upkeep, pearl_armor_kit, pearl_supplies, pending_merchant, trade_chest,
               trading_hall, village_return)
from .expedition_observation import expedition_identity

KEY = "pearl_trading"
PRODUCTIVE = "confirmed_trades_returned"
OVERWORLD = "minecraft:overworld"
SHORT = 256
# No surface route runs this far below sea level. Anything lower is a cave.
SURFACE_FLOOR = 56
LONG = 768
STALE = 6 * 3600
LOAD = {market.GEM: 64, market.FLESH: 128, market.CARROT: 256, market.BEET: 128,
        "minecraft:potato": 128, "minecraft:wheat": 128, "minecraft:stick": 128}
COBBLE, TORCH = "minecraft:cobblestone", "minecraft:torch"
HALL_LOAD = {COBBLE: trading_hall.COBBLE_KEEP + trading_hall.COBBLE_NEEDED,
             TORCH: trading_hall.TORCH_KEEP + trading_hall.TORCH_NEEDED}
CARGO = (set(LOAD) - {market.GEM}) | {item for item, _ in market.LEVEL_GOODS.values()}


def _record(stage, reason, **fields):
    emit_diagnostic("village_trip", stage=stage, reason=reason, **fields)


def _save(client, state):
    if not state.save_checkpoint(inventory.get_inventory(client)):
        raise ValueError("checkpoint_failed")


def _world(state, live):
    identity = expedition_identity(state, live)
    return identity.stable_hash if identity and live.get("dimension") == OVERWORLD else None


def _here(live):
    coords = _finite_vector(live.get("block_position"))
    if not coords or not all(n.is_integer() for n in coords):
        raise ValueError("position_unknown")
    return tuple(map(int, coords))


def _range(home, dest):
    return math.hypot(dest[0] - home[0], dest[2] - home[2])


def _local(book, dest):
    return [v for v in book["merchants"].values() if math.dist(v["position"], dest) <= 96]


def _destination(locations, home, book, counts, now, live=None):
    radius = LONG if book.get("short_verified") is True else SHORT
    candidates = set()
    for row in locations:
        if not isinstance(row, dict) or row.get("dimension") not in (OVERWORLD, "overworld"):
            continue
        dest = pearl_shelter._point([row.get(k) for k in "xyz"])
        if dest and abs(home[1] - dest[1]) <= 32 and _range(home, dest) <= radius:
            candidates.add(dest)
    choices = []
    for dest in sorted(candidates):
        if live and not _day(live, _range(home, dest) + _range(home, _here(live)) / 2, leaving=True):
            continue
        last = max((v["at"] for v in book["visits"] if math.dist(v["position"], dest) <= 72), default=0)
        if last and now - last < 600:
            continue
        known = _local(book, dest)
        if "pending" in book and book["merchants"][book["pending"]["villager"]] not in known:
            continue
        seller = any(v["sells_pearls"] for v in known)
        buyer = any(
            item == market.CARROT or counts[item] >= price + market.KEEP.get(item, 0)
            for v in known for item, price in market.BUYS.get(v.get("profession"), {}).items()
            if item in v["buys"]
        )
        # Find an income source before cycling back to an unaffordable cleric.
        if counts[market.GEM] >= market.MAX_PRICE and seller:
            rank = 0
        elif (counts[market.GEM] >= 4 and not any(v["sells_pearls"] for v in book["merchants"].values())
              and any(v["profession"] == "cleric" and v["level"] < 4 for v in known)):
            rank = 1
        elif buyer and counts[market.GEM] < 32:
            rank = 2
        elif not last:
            rank = 3
        else:
            rank = 4
        choices.append((rank, last, _range(home, dest), dest))
    return min(choices)[-1] if choices else None


def _day(live, distance, *, leaving=False):
    tick = live.get("world_time")
    # Budget both legs at departure and preserve a full return leg while visiting.
    reserve = (12 * distance + 1600) if leaving else (6 * distance + 600)
    return (market.natural(tick) and tick % 24000 + reserve < 11500
            and live.get("is_thundering") is False and live.get("is_raining") is False)


def _route(state, book, live, returning, start=None):
    home = book["trip"]["home"]
    here = _here(live)
    distance = _range(home, here)
    dest = book["trip"]["destination"]
    highest, lowest = home[1] + 40, home[1] - 40
    radius = _range(home, dest) + 112
    if start or not returning:
        lowest = max(lowest, min(home[1] - 20, dest[1] - 20, SURFACE_FLOOR))
    if returning and start:
        # A step over the limit may cancel a leg. Always permit retreat from
        # that position, however far: a refusal here holds the player there
        # for good. Never extend a leg's envelope while walking back.
        highest, lowest = max(highest, start[1]), min(lowest, start[1])
        radius = max(radius, _range(home, start))
    return (book["world"] and _world(state, live) == book["world"]
            and live.get("game_mode") == "survival" and live.get("is_dead") is False
            and live.get("on_fire") is False and live.get("eyes_in_water") is False
            and live.get("has_gui") is False and 14 <= live["health"] <= 20 and 12 <= live["food_level"] <= 20
            and lowest <= here[1] <= highest and distance <= radius
            and (returning or _day(live, distance)))


def _stop(client, state, book, returning=False):
    # Cancellation may finish on the next tick or during the last step down.
    for attempt in range(5):
        live = _read(client, "get_state")
        ensure_alive(client, live)
        if not _route(state, book, live, returning, _here(live)):
            raise ValueError("unsafe_route")
        here = _here(live)
        failure = "movement_unsettled"
        if (live.get("is_pathing") is False and live.get("path_calculating") is False
                and live.get("is_on_ground") is True):
            failure = pearl_shelter._safety_failure(client, here, standing_cell=True)
            if failure is None:
                return here
        if attempt < 4:
            time.sleep(.15)
    _record("stop_check", failure, position=here, returning=returning)
    raise ValueError("unsafe_stop")


@water_hazards.avoiding_water
def _walk(client, state, book, dest, *, returning=False, approach=False, aisle=False):
    def guard(live):
        return _route(state, book, live, returning, here)

    here = _stop(client, state, book, returning)
    if approach:
        if math.dist(here, dest) > (0 if aisle else 1.5) and not navigation.goto(
                client, *dest, timeout=48, radius=0 if aisle else 1,
                tolerance=.1 if aisle else 1.8, check_interval=.5, route_guard=guard):
            if getattr(client, "_last_navigation_survival_abort", False):
                raise SurvivalRecoveryRequired("merchant approach interrupted")
            raise ValueError("approach_blocked")
        reached = _stop(client, state, book, returning)
        if aisle and reached != dest:
            raise ValueError("approach_blocked")
        return reached
    for _ in range(17):
        distance = _range(here, dest)
        if distance <= 8:
            if abs(here[1] - dest[1]) > 8:
                raise ValueError("wrong_elevation")
            return here
        fraction = min(1, 64 / distance)
        x, z = (round(here[i] + fraction * (dest[i] - here[i])) for i in (0, 2))
        if not navigation.goto_xz(client, x, z, timeout=42, tolerance=5, check_interval=.5, route_guard=guard):
            if getattr(client, "_last_navigation_survival_abort", False):
                raise SurvivalRecoveryRequired("village route interrupted")
            raise ValueError("route_blocked")
        here = _stop(client, state, book, returning)
        if _read(client, "get_state")["food_level"] < 17 and not eat_until_hunger(client, minimum_food=18):
            raise SurvivalRecoveryRequired("village travel needs food")
        if _range(here, dest) >= distance:
            raise ValueError("no_route_progress")
        if not returning:
            book["trip"]["route"].append(list(here))
            _save(client, state)
    raise ValueError("travel_limit")


def _accessible(client, pos, single):
    from ..common.chest_pairs import chest_partner
    from ..common.container_reads import _stand_candidates

    block = _read(client, "get_block", **dict(zip("xyz", pos)))
    if block.get("loaded") is not True:
        return False
    if single and (block.get("id") != "minecraft:chest" or block.get("state", {}).get("type") != "single"):
        return False
    if next(_stand_candidates(client, pos), None) is not None:
        return True
    partner = None if single else chest_partner(client, pos)
    if partner and next(_stand_candidates(client, partner), None):
        return True
    return trade_chest.approach(client, pos, block)


def _hall_due(book, uid, role):
    stall = book.get("halls", {}).get(uid, {})
    return role in ("farmer", "cleric") and not (
        stall.get("complete") is True and 0 <= time.time() - stall.get("checked", 0) < 1800)


def _can_build(client, state, book):
    data = state.custom_data
    return ("pending" not in book and not pearl_recovery._pending(client)
            and not data.get("warped_expedition", {}).get("active")
            and not data.get("pearl_ascent_pending") and not data.get("pearl_build_shortage"))


def _torch_batch(client, state, book, counts, free, wanted):
    """One player-grid batch, never at the expense of fletcher cargo or the last fuel."""
    stick, coal, charcoal = "minecraft:stick", "minecraft:coal", "minecraft:charcoal"
    if (stick in wanted or counts[stick] < 5 or max(counts[coal], counts[charcoal]) < 5
            or counts[TORCH] >= HALL_LOAD[TORCH] or counts[COBBLE] < HALL_LOAD[COBBLE] or free < 7):
        return counts, free
    before, slots, raw = merchant.pack(client)
    if before != counts or slots != free:
        raise ValueError("hall_pack_changed")
    if (any(row.get("plain_for_feed") is not True for row in raw["inventory"]
            if row["id"] in {stick, coal, charcoal, TORCH})
            or not pack_upkeep._at_home(_stop(client, state, book), book["trip"]["home"])):
        return counts, free
    goal = counts[TORCH] + 4
    with exclusive_combat_action(client, blocking=False, wait_seconds=.2) as owned:
        if not owned:
            raise ValueError("controls_busy")
        menu = _read(client, "get_screen")
        if menu.get("sync_id") != 0 or menu.get("cursor_empty") is not True:
            raise ValueError("busy_screen")
        if not crafting.ensure(client, TORCH, goal, reserves={stick: 4, coal: 4, charcoal: 4}):
            raise ValueError("hall_craft_unverified")
    after, free, _ = merchant.pack(client)
    if (after[TORCH] != goal or counts[stick] - after[stick] != 1
            or counts[coal] + counts[charcoal] - after[coal] - after[charcoal] != 1):
        raise ValueError("hall_craft_unverified")
    _stop(client, state, book)
    _record("hall", "torch_batch", quantity=4)
    return after, free


def _load(client, state, book):
    if "pending" in book:
        return pending_merchant.travel_pack(client, book)
    home, dest = book["trip"]["home"], book["trip"]["destination"]
    known = _local(book, dest)
    wanted = {item for v in known for item in v["buys"]} if known else {market.CARROT, market.FLESH}
    if not known or any(v["profession"] == "cleric" for v in known):
        wanted.add(market.GEM)
    here = _stop(client, state, book)
    counts, free, _ = merchant.pack(client)
    hall = _can_build(client, state, book) and any(
        _hall_due(book, uid, v["profession"]) for uid, v in book["merchants"].items() if v in known)
    supplies = wanted | {market.CARROT}
    if hall:
        supplies.update(HALL_LOAD)
    rows = pearl_supplies._sources(state, home, here, counts, supplies, trade=True)
    visits = 0
    blocked = set()
    scout = not known and _range(home, dest) <= SHORT
    limits = {**LOAD, **HALL_LOAD}
    for pos, item, single in sorted(rows, key=lambda pair: list(limits).index(pair[1]))[:16]:
        # Preserve six slots for purchases and for travel recovery.
        if item in HALL_LOAD and (not hall or single or not any(
                counts[k] > market.KEEP.get(k, 0) for k in wanted)):
            continue
        if item == market.FLESH and counts[item] >= 64 and counts[item] % 32 == 0:
            continue  # A full stack already pays for two offers.
        if pos in blocked or (item == market.CARROT and market.reserve_count(counts) >= 32
                              and (item not in wanted or (scout and counts[market.FLESH] >= 32))):
            continue
        load = 64 if item == market.CARROT and item not in wanted else limits[item]
        target = min(load, counts[item] + max(0, free - 6) * 64)
        if counts[item] >= target or visits >= 4:
            continue
        if not pack_upkeep._at_home(_stop(client, state, book), home):
            raise ValueError("left_home")
        accessible = _accessible(client, pos, single)
        if not accessible:
            blocked.add(pos)
            _record("skip", "no_verified_access", chest=pos, item=item)
            continue
        elevated = accessible is trade_chest.OVER_RIM
        if elevated:
            if (not pack_upkeep._at_home(_stop(client, state, book), home)
                    or merchant.pack(client)[:2] != (counts, free)):
                raise ValueError("chest_approach_changed")
            _record("approach", "verified_chest_stand", chest=pos, item=item)
        visits += 1
        with observe_access() as access:
            moved = withdraw_bounded_items(client, pos, [item], target_total=target, open_attempts=1,
                                           allow_recovery_access=False, require_plain_feed=True,
                                           require_single_chest=single or elevated)
        if (getattr(client, "_storage_survival_abort", False)
                or getattr(client, "_last_navigation_survival_abort", False)):
            raise SurvivalRecoveryRequired("trade stock withdrawal interrupted")
        after, free_after, _ = merchant.pack(client)
        # Only a refused approach proves the chest was never clicked.
        # Never retry an uncertain click, including a missing receipt.
        if (moved == -1 and access == [(tuple(pos), "approach_refused")]
                and after == counts and free_after == free):
            menu = _read(client, "get_screen")
            if (type(menu.get("sync_id")) is int and menu["sync_id"] == 0 and menu.get("cursor_empty") is True
                    and pack_upkeep._at_home(_stop(client, state, book), home)):
                blocked.add(pos)
                _record("skip", "approach_refused", chest=pos, item=item)
                continue
        free = free_after
        if not market.natural(moved) or after[item] - counts[item] != moved:
            raise ValueError("unverified_withdrawal")
        _record("load", "verified" if moved else "empty", chest=pos, item=item, quantity=moved)
        counts = after
    if free < 6 or market.reserve_count(counts) < 32:
        raise ValueError("travel_reserve")
    if known and not any(counts[k] > market.KEEP.get(k, 0) for k in wanted):
        raise ValueError("no_trade_goods")
    if hall:
        counts, free = _torch_batch(client, state, book, counts, free, wanted)
        if free < 6 or market.reserve_count(counts) < 32:
            raise ValueError("travel_reserve")
    return counts


@water_hazards.avoiding_water
def _tend_hall(client, state, book, villager):
    trip = book["trip"]
    uid = villager["uuid"]
    if (trip.get("hall_attempted") or uid not in book["merchants"] or not _can_build(client, state, book)
            or not _hall_due(book, uid, merchant.profession(villager))):
        return
    # A fresh menu observation is more precise than a pre-approach village scan.
    origin = book["merchants"][uid]["position"]
    live = _read(client, "get_state")
    if (not _day(live, _range(trip["home"], _here(live)) + 200)
            or live["health"] < 18 or live["food_level"] < 18):
        return  # Keep one extra minute for optional work, plus the entire journey home.

    def guard(live=None):
        if live is None:
            _stop(client, state, book)
            if not guard(_read(client, "get_state")):
                raise ValueError("hall_visit_ended")
            return True
        return (_can_build(client, state, book) and _route(state, book, live, False)
                and live["health"] >= 18 and live["food_level"] >= 18
                and math.dist(_here(live), trip["destination"]) <= 104
                and math.dist(_here(live), origin) <= 7)

    guard()
    if trading_hall.tend(client, state, book, villager, guard, lambda: _save(client, state)):
        trip["hall_attempted"] = True
        _stop(client, state, book)
        if not inventory.equip_best_weapon(client):
            raise ValueError("weapon_unavailable")


def _approach(client, state, book, villager, point):
    uid = villager["uuid"]
    if book.get("halls", {}).get(uid, {}).get("complete") is True and villager["distance"] > 8:
        # The aisle survey is local. Reach the neighborhood first, then check
        # that the same vendor is still standing near the original observation.
        _walk(client, state, book, point)
        current = next((v for v in merchant.nearby(client) if v["uuid"] == uid), None)
        if (not current or current["id"] != villager["id"]
                or merchant.profession(current) != merchant.profession(villager)
                or math.dist(point, _finite_vector(current["position"])) > 4):
            raise ValueError("approach_blocked")
        villager = current
        point = tuple(map(math.floor, _finite_vector(current["position"])))
    stand = trading_hall.aisle(client, book, villager)
    if stand is None:
        _walk(client, state, book, point, approach=True)
    else:
        _walk(client, state, book, stand, approach=True, aisle=True)


def _visit(client, state, book, target):
    trip = book["trip"]
    dest = trip["destination"]
    seen = set()

    def guard():
        live = _read(client, "get_state")
        if (_world(state, live) != book["world"] or not _day(live, _range(trip["home"], _here(live)))
                or math.dist(_here(live), dest) > 100):
            raise ValueError("visit_ended")

    for _ in range(5):
        guard()
        counts, _, _ = merchant.pack(client)
        if counts[market.PEARL] >= target or trip["trades"] >= market.MAX_TRADES:
            break
        candidates = []
        for row in merchant.nearby(client):
            point = tuple(map(math.floor, _finite_vector(row["position"])))
            if row["uuid"] in seen or math.dist(point, dest) > 96:
                continue
            if "pending" in book and row["uuid"] != book["pending"]["villager"]:
                continue
            cleric = merchant.profession(row) == "cleric"
            priority = (0 if cleric and counts[market.GEM] >= market.MAX_PRICE and row["level"] >= 4
                        else 1 if cleric and counts[market.FLESH] >= 32
                        else 2 if not cleric else 3)
            candidates.append((priority, row["distance"], row["uuid"], point, row))
        if not candidates:
            break
        _, _, uid, point, villager = min(candidates)
        seen.add(uid)
        if not inventory.equip_best_weapon(client):
            raise ValueError("weapon_unavailable")
        try:
            _approach(client, state, book, villager, point)
        except ValueError as exc:
            if str(exc) != "approach_blocked":
                raise
            _stop(client, state, book)
            _record("skip", "approach_blocked")
            continue
        if "pending" in book:
            if not pending_merchant.authorized(book, time.time(), STALE):
                raise ValueError("pending_authorization_expired")
            pending_merchant.confirm(client, villager, book, guard, lambda: _save(client, state))
            _record("reconcile", "earned_confirmed", pending=False, item=market.GEM, quantity=1)
            return
        while trip["trades"] < market.MAX_TRADES:
            try:
                order = merchant.transact(client, villager, book, target, guard, lambda: _save(client, state))
            except ValueError as exc:
                if "pending" in book or str(exc) not in ("merchant_or_stand_changed", "level_changed"):
                    raise
                _stop(client, state, book)
                _record("skip", str(exc))
                break
            if not order:
                _tend_hall(client, state, book, villager)
                break
            if order.result == market.PEARL and merchant.pack(client)[0][market.PEARL] >= target:
                return


def _unload(client, state, home, trip, counts, free):
    """Only bank trade cargo above its pre-trip amount, never currency or loot."""
    from .iron_stockpile import ROOM_WANTED

    if free >= ROOM_WANTED:
        return
    keeps = trip.get("keeps", {})
    eligible = {k for k in CARGO if market.natural(keeps.get(k)) and counts[k] > keeps[k]}
    if eligible:
        mining_storage.bank_home_excess(client, state, home, ROOM_WANTED, eligible,
                                        {k: max(keeps[k], market.KEEP.get(k, 0)) for k in eligible})


def _return(client, state, book, reason):
    trip = book["trip"]
    home = pearl_shelter._point(trip["home"])
    try:
        if not home or home != _base_anchor(state):
            raise ValueError("home_changed")
        live = _read(client, "get_state")
        ensure_alive(client, live)
        if (not book.get("world") or _world(state, live) != book["world"]
                or live.get("game_mode") != "survival" or live.get("has_gui") is not False
                or live.get("is_pathing") is not False or live.get("path_calculating") is not False):
            raise ValueError("unverified_return_state")
        if (live.get("eyes_in_water") is True or (live.get("is_on_ground") is False
                and surface_recovery.position_is_aquatic(client, _here(live)))):
            with pearl_shelter.movement_guard(client):
                if not surface_recovery._swim_to_loaded_dry_shore(client, _here(live), timeout=12):
                    raise SurvivalRecoveryRequired("village return needs dry shore")
            live = _read(client, "get_state")
            if _world(state, live) != book["world"]:
                raise ValueError("world_changed")
        if live["food_level"] < 16 and not eat_until_hunger(client, minimum_food=18):
            raise SurvivalRecoveryRequired("village return needs food")
        if live["health"] < 16 and not recover_health(client, minimum_health=16, timeout=30):
            raise SurvivalRecoveryRequired("village return needs healing")
        village_return.climb_out(client, state, book, home)
        with pearl_shelter.movement_guard(client):
            here = _stop(client, state, book, returning=True)
            if not pack_upkeep._at_home(here, home):
                if not inventory.equip_best_weapon(client):
                    raise ValueError("weapon_unavailable")
                # Follow the last verified outward stops in reverse. A retry
                # never sends the player back to a stop already passed.
                for point in reversed(trip["route"]):
                    if _range(home, point) + 8 < _range(home, here):
                        here = _walk(client, state, book, point, returning=True)
                here = _walk(client, state, book, home, returning=True)
            if not pack_upkeep._at_home(here, home):
                raise ValueError("return_unverified")
        counts, free, _ = merchant.pack(client)
        if "pending" not in book and not trip.get("reconcile") and not trip.get("cleanup_attempted"):
            trip["cleanup_attempted"] = True
            _unload(client, state, home, trip, counts, free)
            if not pack_upkeep._at_home(_stop(client, state, book, returning=True), home):
                raise ValueError("home_after_storage_unverified")
            counts, _, _ = merchant.pack(client)
    except INTERRUPTS:
        raise
    except Exception as exc:
        _record("recovery", str(exc)[:80], returned=False, pending="pending" in book)
        raise PacingHoldRequired("village return pending") from exc
    book["retry_at"] = time.time() + 600
    if (trip.get("visited") and _range(home, trip["destination"]) <= SHORT and "pending" not in book
            and reason == "visited" and _local(book, trip["destination"])):
        book["short_verified"] = True
    del book["trip"]
    _save(client, state)
    _record("home", reason, destination=trip["destination"], trades=trip["trades"],
            pearls=counts[market.PEARL] - trip["pearls"], emeralds=counts[market.GEM] - trip["emeralds"],
            returned=True, pending="pending" in book)
    return PRODUCTIVE if trip["trades"] and "pending" not in book and reason == "visited" else True


def resume(client, state):
    """After an interruption, only travel home. Never replay an outstanding order."""
    book = state.custom_data.get(KEY)
    if isinstance(book, dict) and "trip" in book:
        if village_return.stalled(client, book["trip"]):
            # Ordinary recovery has other ways home. This hold blocks them all.
            del book["trip"]
            book["retry_at"] = time.time() + 600
            _record("release", "return_stalled", returned=False, pending="pending" in book)
            raise PacingHoldRequired("village return released")
        _return(client, state, book, "interrupted")
        raise PacingHoldRequired("recheck kit after village return")


def attempt(client, state, target):
    data = state.custom_data
    book = data.get(KEY, {})
    scout = data.get("pearl_scout", {})
    if (not isinstance(book, dict) or "trip" in book
            or not isinstance(scout, dict) or not market.natural(scout.get("empty_watches"))
            or not scout["empty_watches"] or pearl_recovery._pending(client)
            or not market.natural(target) or not target or not hasattr(state, "get_locations")):
        return False
    now = time.time()
    try:
        checking = "pending" in book
        if checking and not pending_merchant.authorized(book, now, STALE):
            return False
        locations = state.get_locations("village").get("village")
        home = _base_anchor(state)
        if not locations or not home or book.get("retry_at", 0) > now:
            return False
        live = _read(client, "get_state")
        world = _world(state, live)
        if (not world or book.get("world", world) != world or live["health"] < 18 or live["food_level"] < 18
                or _range(home, _here(live)) > 96):
            return False
        if (market.natural(live.get("world_time")) and live["world_time"] % 24000 >= 23500
                and live.get("is_raining") is False and live.get("is_thundering") is False
                and _destination(locations, home, book or dict(visits=[], merchants={}), merchant.pack(client)[0], now)):
            raise PacingHoldRequired("village departure waiting for dawn")
        if not _day(live, 0, leaving=True):
            return False
        counts, _, _ = merchant.pack(client)
        if counts[market.PEARL] >= target:
            return False
        if not book:
            book = dict(world=world, merchants={}, visits=[])
        if checking:
            pending_merchant.travel_pack(client, book)
        book["merchants"] = {k: v for k, v in book["merchants"].items()
                             if v["seen"] > now - STALE or (checking and k == book["pending"]["villager"])}
        book["visits"] = [v for v in book["visits"] if v["at"] > now - STALE][-31:]
        dest = _destination(locations, home, book, counts, now, live)
        if not dest:
            return False
        if _read(client, "get_version")["capabilities"].get("guarded_trade_v1") is not True:
            return False
        data[KEY] = book
        book["trip"] = dict(home=list(home), destination=list(dest), spent=0, trades=0, route=[], reconcile=checking,
                            pearls=counts[market.PEARL], emeralds=counts[market.GEM])
        _stop(client, state, book)
        _save(client, state)
    except INTERRUPTS:
        raise
    except Exception as exc:
        book.pop("trip", None)
        _record("skip", str(exc)[:80])
        return False

    _record("depart", "verify_earn" if checking else "pearl_shortage", destination=dest)
    reason = "reconciliation_visit" if checking else "visited"
    try:
        with pearl_shelter.movement_guard(client):
            if not pack_upkeep._at_home(_here(live), home):
                _walk(client, state, book, home, returning=True)
            carried, _, _ = merchant.pack(client)
            book["trip"]["keeps"] = {item: carried[item] for item in CARGO}
            counts = _load(client, state, book)
            book["trip"]["emeralds"] = counts[market.GEM]
            departure = _read(client, "get_state")
            if not _day(departure, _range(home, dest), leaving=True):
                raise ValueError("late_departure")
            if (departure["health"] < 18 or departure["food_level"] < 18 or pearl_armor_kit.gaps(client) != {}
                    or not inventory.equip_best_weapon(client)):
                raise ValueError("departure_kit_changed")
            book["visits"].append(dict(position=list(dest), at=now))
            _save(client, state)
            _walk(client, state, book, dest)
            book["trip"]["visited"] = True
            _visit(client, state, book, target)
            if "pending" in book:
                raise ValueError("pending_merchant_unreached")
    except INTERRUPTS:
        raise
    except Exception as exc:
        reason = str(exc)[:80]
        if reason == "no_trade_goods":
            book["visits"].append(dict(position=list(dest), at=now))
        _record("stop", reason, pending="pending" in book)
    return _return(client, state, book, reason)
