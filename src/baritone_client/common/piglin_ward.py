"""Gold keeps piglins calm, so a golden helmet is worn for Nether trips.

Live A1 2026-12-09: 8 of 12 deaths were in the Nether, and the game blamed
piglins for four ("slain by Piglin"). A1 wore no gold, so every adult piglin
was hostile. Defense, though, profiled piglins as calm until proven hostile,
and the bridge reports no mob aggression, so a piglin only counted inside
3.5 m. One death went from 20 health to 0 in 37 s with no defense decision at
all while the blaze search kept walking.

Any golden piece calms piglins. A golden helmet has the same 2 armour points
as an iron one; only its durability is lower, so it is the piece crafted. ``put_on_ward`` swaps one in before the portal.
``equip_best_armor`` leaves gold on in the Nether and puts iron back on in the
Overworld. Defense reads ``wears_gold`` from the combat snapshot. With gold on,
piglins are left alone, because hitting one angers the whole group. Without it
they are hostile at any range.

Live A1 2026-12-10: every Nether trip logged "No golden helmet", and piglins
caused 2 of 7 Nether deaths in one afternoon. A1 had no gold at all, and
nothing ever mined it. So while the ward is missing and the base holds fewer
than ``WARD_GOLD`` ingots, iron trips also dig the gold ore they find
(``gold_wanted``), and ``stock_ward`` smelts it at home and crafts the helmet.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, FrozenSet, List, Optional

from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

logger = logging.getLogger(__name__)

WARD = "minecraft:golden_helmet"
GOLD = "minecraft:gold_ingot"
RAW_GOLD = "minecraft:raw_gold"
#: Overworld gold ore. Nether gold ore drops only nuggets, and mining it
#: angers piglins that see it.
GOLD_ORES: FrozenSet[str] = frozenset({"minecraft:gold_ore", "minecraft:deepslate_gold_ore"})
GOLDEN_ARMOR: FrozenSet[str] = frozenset(
    f"minecraft:golden_{piece}" for piece in ("helmet", "chestplate", "leggings", "boots")
)
#: Gold ingots in one golden helmet.
WARD_GOLD = 5
#: Golden helmets a gold trip mines for: the one crafted at home plus a spare.
#: Live A1 2026-12-16: each helmet wore out in about 30 Nether minutes, so
#: every blaze attempt cost a 30 minute gold trip, the Nether was held 122
#: times and the two hour quota rest kept gold trips away for 95 minutes.
#: A trip whose gold became a helmet therefore skips that rest.
WARD_STOCK = 2
#: Uses left below which a ward is not put on and no longer counts as a
#: helmet. A new golden helmet has 77, so iron's combat floor of 64 would
#: retire it after 13.
WARD_FLOOR = 16
_GOLD_CACHE_SECONDS = 15.0
_CATALOG_RETRY = 1800.0
_REACH = {"max_travel_distance": 96.0, "max_vertical_distance": 32.0}


def in_nether(state: Any) -> bool:
    """Whether a bridge state names the Nether dimension."""
    return isinstance(state, dict) and "nether" in str(state.get("dimension") or "").lower()


def _snapshot(client):
    from ..inventory_evidence import unwrap_inventory, valid_inventory

    try:
        data = unwrap_inventory(client.transport.dispatch("get_inventory", {}))
        if (data and valid_inventory(data) and isinstance(data.get("inventory"), list)
                and isinstance(data.get("armor"), list)):
            return data
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        pass
    return None


def worn_golden(client: Any) -> Dict[str, Dict]:
    """Worn golden armour records, keyed by armour piece."""
    return {item["id"].rsplit("_", 1)[-1]: item for item in (_snapshot(client) or {}).get("armor", [])
            if item.get("id") in GOLDEN_ARMOR and item.get("count", 0) > 0}


def _remember(client: Any, seen: Any) -> None:
    try:
        client._piglin_ward_seen = seen
    except AttributeError:  # a client that takes no attributes just re-reads
        pass


def note_gold(client: Any, snapshot: Any) -> Any:
    """Record on a Nether combat snapshot's player whether gold is worn.

    Re-read at most every 15 s per client: armour changes only through this
    bot's own equips, and each read costs a bridge round trip. Returns the
    snapshot.
    """
    player = snapshot.get("player") if isinstance(snapshot, dict) else None
    if not in_nether(player) or "wears_gold" in player:
        return snapshot
    now = time.monotonic()
    seen = getattr(client, "_piglin_ward_seen", None)
    if not isinstance(seen, tuple) or now - seen[0] > _GOLD_CACHE_SECONDS:
        seen = (now, bool(worn_golden(client)))
        _remember(client, seen)
    player["wears_gold"] = seen[1]
    return snapshot


def kept_ward_pieces(client: Any) -> FrozenSet[str]:
    """Armour slots ``equip_best_armor`` must leave alone: gold worn in the Nether."""
    golden = worn_golden(client)
    if not golden:
        return frozenset()
    try:
        state = client.transport.dispatch("get_state", {})
    except Exception:
        return frozenset()
    return frozenset(golden) if in_nether(state) else frozenset()


def _durable(item: Dict, *, strict: bool) -> bool:
    from .combat_loadout import remaining_durability

    if strict:
        maximum, damage = item.get("max_damage"), item.get("damage")
        return (type(maximum) is int and type(damage) is int
                and 0 <= damage <= maximum - WARD_FLOOR)
    left = remaining_durability(item)
    return left is None or left >= WARD_FLOOR


def _has_ward(items, *, helmet_only=True):
    return any(item.get("id") in GOLDEN_ARMOR and item.get("count", 0) > 0
               and (not helmet_only or item["id"] == WARD) and _durable(item, strict=helmet_only)
               for item in items)


def _wearing_ward(client: Any, *, helmet_only=True) -> bool:
    return _has_ward((_snapshot(client) or {}).get("armor", []), helmet_only=helmet_only)


def _fresh_carried(client: Any, *, helmet_only=True) -> List[Dict]:
    """Only a helmet preserves the iron-tier loadout required at a spawner."""
    from .combat_loadout import remaining_durability

    data = _snapshot(client) or {}
    carried = [
        item
        for item in data.get("inventory", []) or []
        if item.get("id") in GOLDEN_ARMOR and (not helmet_only or item.get("id") == WARD)
        and int(item.get("count", 0) or 0) > 0 and _durable(item, strict=helmet_only)
    ]
    return sorted(carried, key=lambda item: (item.get("id") != WARD, -(remaining_durability(item) or 999)))


def _provision(client: Any, state: Any) -> None:
    """Withdraw a banked ward, else craft one from carried or banked gold.

    Never mines gold: a missing ward must not turn a Nether trip into a
    gold-mining trip.
    """
    from .inventory import count_item, withdraw_required_from_catalog
    from .resources import ensure_supplies

    withdraw_required_from_catalog(client, {WARD: count_item(client, WARD) + 1}, state=state, **_REACH)
    if _fresh_carried(client):
        return
    if count_item(client, GOLD) < WARD_GOLD:
        withdraw_required_from_catalog(client, {GOLD: WARD_GOLD}, state=state, **_REACH)
    if count_item(client, GOLD) < WARD_GOLD and count_item(client, RAW_GOLD):
        stock_ward(client, state)
        return
    if count_item(client, GOLD) >= WARD_GOLD:
        ensure_supplies(client, {WARD: count_item(client, WARD) + 1}, timeout=120)


def _recover_player_menu(client: Any) -> bool:
    """Reconcile a rejected click without dropping items from a cursor."""
    def screen():
        raw = client.transport.dispatch("get_screen", {})
        return raw.get("data", raw)

    menu = screen()
    if menu.get("cursor_empty") is not True:
        return False
    if menu.get("sync_id", -1) > 0:
        client.transport.dispatch("close_screen", {})
        menu = screen()
    return (menu.get("type") in ("InventoryMenu", "PlayerScreenHandler")
            and menu.get("sync_id") == 0 and menu.get("cursor_empty") is True)


def _stronger_spare(snapshot):
    """Prefer a durable carried spare before departure when wear is near the floor."""
    def remaining(item):
        if item.get("id") == WARD and item["count"] == 1 and _durable(item, strict=True):
            return item["max_damage"] - item["damage"]
        return 0

    worn = max(map(remaining, snapshot["armor"]), default=0)
    return (WARD_FLOOR <= worn < 2 * WARD_FLOOR
            and any(remaining(item) >= 2 * WARD_FLOOR for item in snapshot["inventory"]))


def preserve_returned_ward(client):
    """Rest the gold helmet only after a safe, stationary Overworld return."""
    from .armor_swap import swap_armor_in
    from .chest_pairs import _data
    from .inventory import MIN_COMBAT_ARMOR_DURABILITY

    try:
        snapshot = _snapshot(client)
        if snapshot is None or not any(i["id"] == WARD and i["count"] for i in snapshot["armor"]):
            return
        spare = next((i for i in snapshot["inventory"]
                      if i["id"] in {"minecraft:netherite_helmet", "minecraft:diamond_helmet", "minecraft:iron_helmet"}
                      and i["count"] == 1 and type(i.get("damage")) is int and type(i.get("max_damage")) is int
                      and 0 <= i["damage"] <= i["max_damage"] - MIN_COMBAT_ARMOR_DURABILITY), None)
        if spare is None:
            return
        menu = _data(client.transport.dispatch("get_screen", {}))
        if (menu.get("cursor_empty") is not True or menu.get("sync_id") != 0
                or menu.get("type") not in ("InventoryMenu", "PlayerScreenHandler")):
            return
        live = _data(client.transport.dispatch("get_state", {}))
        if (live.get("dimension") not in ("minecraft:overworld", "overworld")
                or live.get("is_dead") is not False or live.get("is_pathing") is not False
                or live.get("is_on_ground") is not True or not 18 <= live.get("health", 0) <= 20):
            return
        fresh = _snapshot(client)
        if fresh is None or fresh["armor"] != snapshot["armor"] or spare not in fresh["inventory"]:
            return
        _remember(client, None)
        swap_armor_in(client, "helmet", spare)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        logger.warning("Could not rest the golden helmet after return: %s", exc)


def put_on_ward(client: Any, state: Any = None, *, provision: bool = True) -> bool:
    """Wear a golden helmet for a Nether trip; True once durable gold is worn.

    Overworld departure needs a confirmed golden helmet. Once in the Nether,
    defense treats piglins as hostile if the ward is lost.
    ``provision=False`` only equips a ward that is already carried. Use it
    in the Nether, where storage is out of reach.
    """
    from .armor_swap import ArmorSwapNotStarted, swap_armor_in

    snapshot = _snapshot(client)
    if snapshot is None:
        return False
    upgrading = _has_ward(snapshot["armor"], helmet_only=provision)
    if upgrading and (not provision or not _stronger_spare(snapshot)):
        return True
    try:
        if provision and not _has_ward(snapshot["inventory"]):
            try:
                _provision(client, state)
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
            except Exception:
                _discount_catalog(state)
                raise
            if not _fresh_carried(client):
                _discount_catalog(state)
        for attempt in range(2):
            carried = _fresh_carried(client, helmet_only=provision)
            if upgrading and (not carried or carried[0]["max_damage"] - carried[0]["damage"] < 2 * WARD_FLOOR):
                return _wearing_ward(client)
            if not carried:
                return False
            try:
                swap_armor_in(client, str(carried[0]["id"]).rsplit("_", 1)[-1], carried[0])
                return _wearing_ward(client, helmet_only=provision)
            except ArmorSwapNotStarted:
                if attempt or not _recover_player_menu(client):
                    raise
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        logger.warning("Could not put on a golden helmet for piglins: %s", exc)
        # A failed optional upgrade leaves the durable helmet already worn.
        return upgrading and _wearing_ward(client, helmet_only=provision)
    finally:
        _remember(client, None)
    return False


def _discount_catalog(state):
    """After an unsuccessful retrieval, temporarily rely on carried supplies."""
    custom = getattr(state, "custom_data", None)
    if isinstance(custom, dict):
        custom["ward_catalog_retry"] = time.time() + _CATALOG_RETRY


def _banked_near_home(state: Any, items) -> int:
    """How many of ``items`` the catalog last saw within ward reach of home."""
    import math

    from .food_supply import _base_anchor
    from .storage_catalog import catalog_for

    custom = getattr(state, "custom_data", None)
    retry = custom.get("ward_catalog_retry") if isinstance(custom, dict) else None
    if (items in ((GOLD,), (WARD,)) and type(retry) in (int, float)
            and 0 < retry - time.time() <= _CATALOG_RETRY):
        return 0
    anchor = _base_anchor(state)
    if anchor is None or not getattr(state, "checkpoint_dir", None):
        return 0
    try:
        catalog = catalog_for(None, state)
        rows = []
        for item in items:
            # A vanilla gold helmet has 77 uses. Catalog counts are only
            # hints; verify live durability again before entering the portal.
            filters = {"max_damage_taken": 77 - WARD_FLOOR} if item == WARD else {}
            rows.extend(catalog.find_item(item, **filters))
    except Exception:
        return 0
    total = 0
    for row in rows:
        try:
            x, y, z = int(row["x"]), int(row["y"]), int(row["z"])
            count = int(row.get("count") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if ("overworld" in str(row.get("dimension", ""))
                and abs(y - anchor[1]) <= _REACH["max_vertical_distance"]
                and math.hypot(x - anchor[0], z - anchor[2]) <= _REACH["max_travel_distance"]):
            total += count
    return total


def gold_wanted(client: Any, state: Any) -> Optional[bool]:
    """No ward worn, carried or banked near home, and too little gold to make one.

    Counts carried ingots and raw gold, and ingots banked within reach. An
    unknown inventory authorizes neither a gold detour nor departure.
    """
    try:
        snapshot = _snapshot(client)
        if snapshot is None:
            return None
        if _has_ward(snapshot["armor"]) or _has_ward(snapshot["inventory"]):
            return False
        carried = sum(item["count"] for item in snapshot["inventory"] if item.get("id") in (GOLD, RAW_GOLD))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None
    if carried >= WARD_GOLD or _banked_near_home(state, (WARD,)):
        return False
    return carried + _banked_near_home(state, (GOLD,)) < WARD_GOLD


_DEPARTURE_RETRY = 900.0
_RETRY_KEY = "ward_departure_retry"
_DEFERRALS_KEY = "ward_departure_deferrals"
# Deferrals in a row before the failure is charged to the objective again, so
# a helmet that can never be made still reaches the abandon/rearm path.
MAX_DEFERRALS = 3
_HOLD_SINCE_KEY = "ward_hold_since"


def _custom(state: Any) -> Optional[Dict]:
    custom = getattr(state, "custom_data", None)
    return custom if isinstance(custom, dict) else None


def defer_departure(state: Any, *, now: Optional[float] = None) -> float:
    """Back off after a departure that could not put on a helmet.

    Without this the failed craft or equip was retried on the next turn,
    charged as a failed attempt and, after three, abandoned the objective
    while gold sat in the pack. Returns the retry time (0 if unrecorded).
    """
    custom = _custom(state)
    if custom is None:
        return 0.0
    retry = (time.time() if now is None else float(now)) + _DEPARTURE_RETRY
    custom[_RETRY_KEY] = retry
    count = custom.get(_DEFERRALS_KEY)
    custom[_DEFERRALS_KEY] = (count if type(count) is int and count >= 0 else 0) + 1
    return retry


def deferrals_exhausted(state: Any) -> bool:
    """True once enough consecutive departures failed that the failure must count."""
    custom = _custom(state)
    count = custom.get(_DEFERRALS_KEY) if custom is not None else None
    return type(count) is int and count >= MAX_DEFERRALS


def note_departed(state: Any) -> None:
    """A helmet is worn and the trip is leaving: forget every deferral and the hold."""
    custom = _custom(state)
    if custom is not None:
        for key in (_RETRY_KEY, _DEFERRALS_KEY, _HOLD_SINCE_KEY):
            custom.pop(key, None)


def clear_departure_deferral(state: Any) -> None:
    custom = _custom(state)
    if custom is not None:
        custom.pop(_RETRY_KEY, None)


def _departure_wait(state: Any, now: float) -> float:
    custom = _custom(state)
    retry = custom.get(_RETRY_KEY) if custom is not None else None
    return retry - now if type(retry) in (int, float) and 0 < retry - now <= _DEPARTURE_RETRY else 0.0


def ward_hold_age(state: Any, *, now: Optional[float] = None) -> Optional[float]:
    """Seconds the Nether has been held for a missing ward, or None when not held."""
    custom = _custom(state)
    since = custom.get(_HOLD_SINCE_KEY) if custom is not None else None
    if type(since) not in (int, float):
        return None
    return max(0.0, (time.time() if now is None else float(now)) - since)


def _track_hold(state: Any, *, now: Optional[float] = None) -> None:
    """Persist when the hold began, so its age spans retries and restarts."""
    custom = _custom(state)
    if custom is not None and type(custom.get(_HOLD_SINCE_KEY)) not in (int, float):
        custom[_HOLD_SINCE_KEY] = time.time() if now is None else float(now)


def nether_ward_hold_reason(client: Any, state: Any, dimension: Any) -> str:
    """Why an Overworld bot should not start a Nether trip yet; "" to go.

    Live A1 2026-12-12: once the food reserve was met it chose the blaze
    phase at once with no gold at all, though piglins, a witch at the portal
    and hoglins caused most of its Nether deaths on 2026-12-08..09. Gold trips
    are local work, so they still run while this holds. A bot already in the
    Nether is never held. Recheck unknown inventory before departure.
    """
    if "overworld" not in str(dimension or "").lower():
        return ""
    wanted = gold_wanted(client, state)
    if wanted is None:
        return "waiting for verified golden helmet inventory before Nether departure"
    if not wanted:
        # Enough gold (or a helmet) is on hand. If the last departure could not
        # put it on, give local work a window before trying again.
        wait = _departure_wait(state, time.time())
        if wait > 0 and not _wearing_ward(client) and not _fresh_carried(client):
            _track_hold(state)
            return (f"golden helmet could not be crafted or worn; retrying the Nether "
                    f"departure in {int(wait // 60) + 1} min")
        clear_departure_deferral(state)
        if _wearing_ward(client):
            note_departed(state)
        # Not yet worn: keep the hold's start and the deferral count, so
        # the age and the budget span the whole failing stretch.
        return ""
    _track_hold(state)
    return (f"no golden helmet and under {WARD_GOLD} gold to make one; holding the "
            "Nether until a gold trip finds some (piglins attack without gold)")


def stock_ward(client: Any, state: Any) -> str:
    """At home after a mining trip: smelt carried raw gold, then craft a ward.

    The helmet is crafted only when none is worn or carried and five ingots
    are carried. Returns a short detail for the trip's report ("" if idle).
    """
    from .inventory import count_item

    done = []
    try:
        raw = count_item(client, RAW_GOLD)
        if raw > 0:
            from .livestock_food import _home_furnace
            from .resources import _smelt_with_furnace

            before = count_item(client, GOLD)
            _smelt_with_furnace(client, GOLD, before + raw, _home_furnace(client, state))
            done.append(f"smelted {max(0, count_item(client, GOLD) - before)} gold")
        has_ward = _wearing_ward(client) or _fresh_carried(client)
        if not has_ward and count_item(client, GOLD) >= WARD_GOLD:
            from .resources import ensure_supplies

            ensure_supplies(client, {WARD: count_item(client, WARD) + 1}, timeout=120)
            if _fresh_carried(client):
                done.append("crafted a golden helmet for piglins")
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        logger.warning("Could not stock the piglin ward: %s", exc)
        done.append(f"gold stocking failed ({exc})")
    return "; ".join(done)
