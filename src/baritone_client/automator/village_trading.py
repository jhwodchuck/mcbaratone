"""Daylight supply runs to observed villages during an Ender pearl shortage."""

import math
import time

from ..common import inventory, merchant_visit as merchant, navigation, pearl_market as market
from ..common import pearl_recovery, pearl_shelter, surface_recovery, water_hazards
from ..common.combat import eat_until_hunger, ensure_alive
from ..common.container_reads import observe_access
from ..common.container_transfer import withdraw_bounded_items
from ..common.food_supply import _base_anchor
from ..common.health_recovery import recover_health
from ..common.path_lighting import INTERRUPTS, _read
from ..common.tasks import PacingHoldRequired, SurvivalRecoveryRequired
from ..common.tunnel_travel_defense import _finite_vector
from ..observability import emit_diagnostic
from . import mining_storage, pack_upkeep, pearl_armor_kit, pearl_supplies
from .expedition_observation import expedition_identity

KEY = "pearl_trading"
PRODUCTIVE = "confirmed_trades_returned"
OVERWORLD = "minecraft:overworld"
SHORT = 256
LONG = 768
STALE = 6 * 3600
LOAD = {market.GEM: 64, market.FLESH: 128, market.CARROT: 256, market.BEET: 128,
        "minecraft:potato": 128, "minecraft:wheat": 128, "minecraft:stick": 128}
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
        seller = any(v["sells_pearls"] for v in known)
        buyer = any(market.CARROT in v["buys"] for v in known)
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
    vertical = 40
    radius = _range(home, book["trip"]["destination"]) + 112
    if returning and start:
        # A step over the limit may cancel a leg. Permit retreat from that
        # position but never extend a leg's envelope while walking back.
        vertical = max(vertical, min(48, abs(start[1] - home[1])))
        radius = max(radius, min(radius + 12, _range(home, start)))
    return (book["world"] and _world(state, live) == book["world"]
            and live.get("game_mode") == "survival" and live.get("is_dead") is False
            and live.get("on_fire") is False and live.get("eyes_in_water") is False
            and live.get("has_gui") is False and 14 <= live["health"] <= 20 and 12 <= live["food_level"] <= 20
            and abs(here[1] - home[1]) <= vertical and distance <= radius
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
def _walk(client, state, book, dest, *, returning=False, approach=False):
    def guard(live):
        return _route(state, book, live, returning, here)

    here = _stop(client, state, book, returning)
    if approach:
        if math.dist(here, dest) > 1.5 and not navigation.goto(
                client, *dest, timeout=48, radius=1, tolerance=1.8, check_interval=.5, route_guard=guard):
            raise ValueError("approach_blocked")
        return _stop(client, state, book, returning)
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
    return bool(partner and next(_stand_candidates(client, partner), None))


def _load(client, state, book):
    home, dest = book["trip"]["home"], book["trip"]["destination"]
    known = _local(book, dest)
    wanted = {item for v in known for item in v["buys"]} if known else {market.CARROT, market.FLESH}
    if not known or any(v["profession"] == "cleric" for v in known):
        wanted.add(market.GEM)
    here = _stop(client, state, book)
    counts, free, _ = merchant.pack(client)
    rows = pearl_supplies._sources(state, home, here, counts, wanted | {market.CARROT}, trade=True)
    visits = 0
    blocked = set()
    scout = not known and _range(home, dest) <= SHORT
    for pos, item, single in sorted(rows, key=lambda pair: list(LOAD).index(pair[1]))[:16]:
        # Preserve six slots for purchases and for travel recovery.
        if item == market.FLESH and counts[item] >= 64 and counts[item] % 32 == 0:
            continue  # A full stack already pays for two offers.
        if pos in blocked or (item == market.CARROT and market.reserve_count(counts) >= 32
                              and (item not in wanted or (scout and counts[market.FLESH] >= 32))):
            continue
        load = 64 if item == market.CARROT and item not in wanted else LOAD[item]
        target = min(load, counts[item] + max(0, free - 6) * 64)
        if counts[item] >= target or visits >= 4:
            continue
        if not pack_upkeep._at_home(_stop(client, state, book), home):
            raise ValueError("left_home")
        if not _accessible(client, pos, single):
            blocked.add(pos)
            _record("skip", "no_verified_access", chest=pos, item=item)
            continue
        visits += 1
        with observe_access() as access:
            moved = withdraw_bounded_items(client, pos, [item], target_total=target, open_attempts=1,
                                           allow_recovery_access=False, require_plain_feed=True,
                                           require_single_chest=single)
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
    return counts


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
            _walk(client, state, book, point, approach=True)
        except ValueError as exc:
            if str(exc) != "approach_blocked":
                raise
            _stop(client, state, book)
            _record("skip", "approach_blocked")
            continue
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
        if "pending" not in book and not trip.get("cleanup_attempted"):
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
        _return(client, state, book, "interrupted")
        raise PacingHoldRequired("recheck kit after village return")


def attempt(client, state, target):
    data = state.custom_data
    book = data.get(KEY, {})
    scout = data.get("pearl_scout", {})
    if (not isinstance(book, dict) or "trip" in book or "pending" in book
            or not isinstance(scout, dict) or not market.natural(scout.get("empty_watches"))
            or not scout["empty_watches"] or pearl_recovery._pending(client)
            or not market.natural(target) or not target or not hasattr(state, "get_locations")):
        return False
    now = time.time()
    try:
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
        book["merchants"] = {k: v for k, v in book["merchants"].items() if v["seen"] > now - STALE}
        book["visits"] = [v for v in book["visits"] if v["at"] > now - STALE][-31:]
        dest = _destination(locations, home, book, counts, now, live)
        if not dest:
            return False
        if _read(client, "get_version")["capabilities"].get("guarded_trade_v1") is not True:
            return False
        data[KEY] = book
        book["trip"] = dict(home=list(home), destination=list(dest), spent=0, trades=0, route=[],
                            pearls=counts[market.PEARL], emeralds=counts[market.GEM])
        _stop(client, state, book)
        _save(client, state)
    except INTERRUPTS:
        raise
    except Exception as exc:
        book.pop("trip", None)
        _record("skip", str(exc)[:80])
        return False

    _record("depart", "pearl_shortage", destination=dest)
    reason = "visited"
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
    except INTERRUPTS:
        raise
    except Exception as exc:
        reason = str(exc)[:80]
        if reason == "no_trade_goods":
            book["visits"].append(dict(position=list(dest), at=now))
        _record("stop", reason, pending="pending" in book)
    return _return(client, state, book, reason)
