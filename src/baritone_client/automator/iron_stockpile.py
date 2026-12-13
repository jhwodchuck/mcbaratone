"""A standing iron stockpile: mine when stock runs low, smelt, and bank the rest.

Iron used to come from one phase (`FOOD_AND_IRON`) that is marked done once and
never reopens, so a bot that died and lost its kit could not get iron back, and
the only repeatable path (armour recovery) mined only with armour already worn.
Live A1 2026-10-01: 400+ iron ore within 96 blocks of the base, 3 ingots held,
0 armour, no iron-getting step eligible at all.

The repo's other iron job, `common.iron_supply.run_iron_cycle`, belongs to the
dedicated fleet *iron supplier* role: it mines with Baritone's `mine` and needs
a sibling roster to be assigned to a bot at all. A lone balanced bot such as A1
never gets it, so this module is separate on purpose and mines with the
bounded `tunnel_miner` instead of `mine`.

Home iron refills and gold trips compete separately from armour upkeep.
Carried plus banked iron below ``LOW_STOCK`` calls for a refill. A trip digs one staircase
from a safe surface entrance (reused on later trips), mines the nearest iron
with ``tunnel_miner`` and its planner, retraces its own trail, smelts, and keeps
only an armour set's worth on the bot: a bot that dies 50 times a day must not
carry the stockpile.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .local_opportunity import LocalOpportunity, OpportunityKind

GOLD_TRIP_SCORE = 175
IRON_REFILL_SCORE = 185
GOLD_TRIP_REASON = "no golden armour for piglins; prepare an iron pickaxe if needed and mine gold"

IRON_INGOT = "minecraft:iron_ingot"
IRON_PICKAXE = "minecraft:iron_pickaxe"
#: Ingots carried before an iron pickaxe is made: three for it, four kept for
#: armour. A stone pickaxe ended 5 of 6 productive A1 trips (2026-12-10/11)
#: after about 40 tunnel moves, and it cannot mine gold at all.
IRON_PICKAXE_MIN_INGOTS = 7
RAW_IRON = "minecraft:raw_iron"
TORCH = "minecraft:torch"
KEY = "iron_stockpile"

#: Refill below this many ingots (carried + raw + banked), up to ``TARGET_STOCK``.
LOW_STOCK = 32
TARGET_STOCK = 64
#: Rest between gold trips: trips that run with iron stocked, while the piglin
#: ward is short and an iron-tier pickaxe is carried. Live A1 2026-12-12: its
#: first iron-pickaxe trip lifted stock from 26 to 61, and with gold dug only
#: on iron trips, no trip ran again.
GOLD_TRIP_REST = 7200.0
MAX_RAW_PER_TRIP = 48
#: One armour set's worth stays carried so armour can be crafted at once.
CARRY_RESERVE = 24
HEALTH_MIN = 18.0
FOOD_MIN = 14
TRIP_SECONDS = 1200
#: Without enough torches the tunnel is dark: a sealed 1x2 tunnel is a poor spawn
#: area, but the trip is shorter and leaves sooner when a mob shows.
DARK_TRIP_SECONDS = 600
DARK_PATIENCE = 5.0
TORCH_RETRY_SECONDS = 3600.0
ROOM_WANTED = 10
STORAGE_FOOD_RESERVE = 64
#: Clutter worth banking before a trip. Never tools, food, torches or armour.
CLUTTER = frozenset(
    "minecraft:" + name
    for name in (
        "dirt", "coarse_dirt", "netherrack", "cobblestone_slab", "feather",
        "rabbit_hide", "andesite", "diorite", "granite", "tuff", "gravel", "sand",
        "bone", "rotten_flesh", "spider_eye", "string", "gunpowder", "flint",
        "poisonous_potato", "cobbled_deepslate", "moss_block", "wildflowers",
        "oak_sapling", "birch_sapling", "acacia_sapling", "spruce_sapling",
        "amethyst_shard", "amethyst_block",  # no phase uses either; 2 of 27 A1 slots
        # Nether spoil carried home; no phase builds with it (3 A1 slots 12-09).
        "nether_bricks", "nether_brick_fence", "soul_soil", "soul_sand", "basalt",
    )
)
MIN_Y = 12
MIN_TORCHES = 4
WANT_TORCHES = 12
SUCCESS_REST = 300.0
FAIL_BACKOFF = (600.0, 1800.0, 5400.0, 14400.0)
BANK_RADIUS = 96.0
BANK_VERTICAL = 16.0
RING = (16, 20, 24)
HEADINGS = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1))
GROUND = frozenset(
    "minecraft:" + name for name in ("grass_block", "dirt", "coarse_dirt", "podzol", "stone")
)
AIR = frozenset({"minecraft:air", "minecraft:cave_air"})


def _record(state: Any) -> dict:
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        return {}
    record = custom.get(KEY)
    if not isinstance(record, dict):
        record = {}
        custom[KEY] = record
    return record


def _count(client: Any, item: str) -> int:
    from ..common.inventory import count_item

    try:
        return max(0, int(count_item(client, item) or 0))
    except Exception:
        return 0


def _live(client: Any) -> dict:
    try:
        live = client.transport.dispatch("get_state", {})
    except Exception:
        return {}
    live = live.get("data", live) if isinstance(live, dict) else {}
    return live if isinstance(live, dict) else {}


def banked_iron(client: Any, state: Any) -> int:
    """Ingots cataloged in home storage."""
    from math import hypot

    from ..common.storage_catalog import catalog_for
    from .armor_recovery import _home

    anchor = _home(state)
    if anchor is None:
        return 0
    try:
        rows = catalog_for(client, state).find_item(IRON_INGOT)
    except Exception:
        return 0
    return sum(
        int(row.get("count", 0) or 0)
        for row in rows
        if "overworld" in str(row.get("dimension", "overworld"))
        and hypot(row["x"] - anchor[0], row["z"] - anchor[2]) <= BANK_RADIUS
        and abs(row["y"] - anchor[1]) <= BANK_VERTICAL
    )


def iron_stock(client: Any, state: Any) -> int:
    return _count(client, IRON_INGOT) + _count(client, RAW_IRON) + banked_iron(client, state)


#: Mobs spawn in the open from dusk; the walk to the mine starts in daylight.
DEPARTURE_DAY_END = 12000


def _night(live) -> bool:
    """Only a reported night holds a trip: an unknown clock keeps the old behaviour.

    Live A1 2026-12-12: three gold trips in a row were driven back by
    creepers, zombies and skeletons on the walk out at night.
    """
    value = live.get("world_time")
    return type(value) is int and value >= 0 and value % 24000 >= DEPARTURE_DAY_END


def _departure_stock(client, state, signals):
    """One validated snapshot for both equipment and carried stock."""
    from ..common.tunnel_miner import TunnelMiner, IRON_TIER_PICKAXES
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..inventory_evidence import _carried_slots
    from .weapon_upkeep import has_usable

    if signals is not None:
        if not getattr(signals, "observed", True) or not getattr(signals, "entities_observed", True):
            return None
        if float(getattr(signals, "health", 0.0) or 0.0) < HEALTH_MIN:
            return None
        if int(getattr(signals, "nearby_hostiles", 0) or 0) > 0:
            return None
    try:
        guard = TunnelMiner(client, surface_y=0, deadline=time.monotonic())
        live = guard.state()
        if (
            live["is_dead"]
            or live.get("dimension") not in ("minecraft:overworld", "overworld")
            or live["health"] < HEALTH_MIN
            or int(live.get("food_level", live.get("food", 0)) or 0) < FOOD_MIN
            or _night(live)
            or (signals is None and guard.hostiles(live))
        ):
            return None
        slots = _carried_slots(client.transport.dispatch("get_inventory", {})) or []
        tools = [i for i in slots if i["count"] and type(i.get("max_damage")) is int
                 and type(i.get("damage")) is int and 0 <= i["damage"] < i["max_damage"]]
        picks = [i for i in tools if i["id"] in IRON_TIER_PICKAXES or i["id"] == "minecraft:stone_pickaxe"]
        if not has_usable(tools, "weapon") or not has_usable(picks, "pickaxe"):
            return None
        return sum(i["count"] for i in slots if i["id"] in (IRON_INGOT, RAW_IRON)) + banked_iron(client, state)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None


def select_mining_job(client, state, signals, current, cooldown_ready=None):
    """Choose by stock and verify the selected job's own clocks and departure gates."""
    if state is None:
        return None
    return _mining_offer(client, state, current, cooldown_ready, _departure_stock(client, state, signals))


def _mining_offer(client, state, current, cooldown_ready, stock):
    rec = _record(state)
    iron = OpportunityKind.IRON_REFILL
    gold = OpportunityKind.GOLD_TRIP
    iron_ready = current >= float(rec.get("next_trip", 0) or 0) and (
        cooldown_ready is None or cooldown_ready(iron, current))
    gold_ready = current >= max(float(rec.get(k, 0) or 0) for k in ("gold_retry", "gold_next")) and (
        cooldown_ready is None or cooldown_ready(gold, current))
    if not (iron_ready or gold_ready):
        return None
    if stock is None:
        return None
    if stock < LOW_STOCK:
        if iron_ready:
            return LocalOpportunity(iron, IRON_REFILL_SCORE, f"iron stock {stock} is below {LOW_STOCK}",
                                    target_item=RAW_IRON)
    elif gold_ready and gold_trip_due(client, state, now=current):
        return LocalOpportunity(gold, GOLD_TRIP_SCORE, GOLD_TRIP_REASON, target_item="minecraft:raw_gold")
    return None


def supply_due(client: Any, state: Any, signals: Any = None, *, now: Optional[float] = None) -> bool:
    return select_mining_job(client, state, signals, time.time() if now is None else now) is not None


def run_mining_job(client, state, kind, cooldown_ready):
    """Recheck the same job at dispatch. Never redirect one job into another."""
    now = time.time()
    stock = _departure_stock(client, state, None)
    if stock is None:
        return False, "mining departure unsafe or unverified", 0, 0
    offer = _mining_offer(client, state, now, cooldown_ready, stock)
    if offer is None or offer.kind is not kind:
        return False, "mining job is no longer eligible", 0, 0
    return run_supply_trip(client, state, now=now, expected=kind, stock=stock)


def gold_trip_due(client: Any, state: Any, *, now: Optional[float] = None) -> bool:
    """Allow home preparation before requiring the tool needed for departure."""
    from ..common.piglin_ward import gold_wanted
    from .armor_recovery import _home

    current = time.time() if now is None else float(now)
    rec = _record(state)
    if current < max(float(rec.get(k, 0) or 0) for k in ("gold_next", "gold_retry")):
        return False
    ready = _gold_pickaxe_ready(client)
    if ready is None:
        return False
    if not ready:
        # Preparation already knows how to smelt and craft a replacement.
        # A usable stone tool can satisfy routine kit checks indefinitely.
        if (_home(state) is None or not _has_stick_wood(client)
                or _count(client, IRON_INGOT) + _count(client, RAW_IRON) < IRON_PICKAXE_MIN_INGOTS):
            return False
    return gold_wanted(client, state)


def _gold_pickaxe_ready(client: Any) -> Optional[bool]:
    """Unknown durability cannot authorize a trip or a speculative duplicate."""
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..common.tunnel_miner import IRON_TIER_PICKAXES, PICKAXE_RETURN_RESERVE
    from ..inventory_evidence import _carried_slots

    try:
        slots = _carried_slots(client.transport.dispatch("get_inventory", {}))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None
    if not slots:
        return None
    unknown = False
    for item in slots:
        if item["id"] not in IRON_TIER_PICKAXES or not item["count"]:
            continue
        maximum, damage = item.get("max_damage"), item.get("damage")
        if type(maximum) is not int or type(damage) is not int or not 0 <= damage < maximum:
            unknown = True
        elif maximum - damage > PICKAXE_RETURN_RESERVE:
            return True
    return None if unknown else False


# -- entrance ---------------------------------------------------------------
def _block(client: Any, x: int, y: int, z: int) -> str:
    try:
        return str(client.transport.dispatch("get_block", {"x": x, "y": y, "z": z}).get("id", ""))
    except Exception:
        return ""


def _surface(client: Any, x: int, z: int, y_hint: int) -> Optional[int]:
    """Y of the first solid block from above, or None when it is unusable."""
    for y in range(y_hint + 12, y_hint - 13, -1):
        block = _block(client, x, y, z)
        if not block or block == "minecraft:void_air":
            return None
        if block in AIR:
            continue
        if block in GROUND and _block(client, x, y + 1, z) in AIR and _block(client, x, y + 2, z) in AIR:
            return y
        return None
    return None


def choose_entrance(client: Any, state: Any) -> Optional[Tuple[int, int, int]]:
    """A feet cell on open, plain ground just outside the base's built zone."""
    from .armor_recovery import _home
    from .base_lighting import lighting_zone

    anchor = _home(state)
    if anchor is None:
        return None
    zone = lighting_zone(state)
    bad = {tuple(c) for c in _record(state).get("bad_entrances", [])}
    for radius in RING:
        for dx, dz in HEADINGS:
            x = anchor[0] + dx * radius // (2 if dx and dz else 1)
            z = anchor[2] + dz * radius // (2 if dx and dz else 1)
            if zone and zone[0] - 3 <= x <= zone[2] + 3 and zone[1] - 3 <= z <= zone[3] + 3:
                continue
            ground = _surface(client, x, z, anchor[1])
            if ground is not None and (x, ground + 1, z) not in bad:
                return (x, ground + 1, z)
    return None


def _settle_into_pit(client: Any, rec: Dict[str, Any], entrance: Tuple[int, int, int]) -> Tuple[int, int, int]:
    """Move a fresh descent's entrance down onto the floor of an open pit beside it.

    Called standing at the entrance. Returns the entrance to dig from: the
    pit floor once the bot verifiably stands on it, else the old entrance.
    """
    from ..common.navigation import goto
    from ..common.tunnel_miner import _unwrap
    from ..common.tunnel_planner import PIT_VIEW_RADIUS, View, pit_floor

    try:
        data = _unwrap(client.transport.dispatch("get_view", {"radius": PIT_VIEW_RADIUS}))
        voxels = {(int(v["x"]), int(v["y"]), int(v["z"])): str(v.get("id", "")) for v in data.get("voxels", [])}
    except Exception as exc:
        print(f"IRON SUPPLY: could not read the ground around the entrance ({exc})")
        return entrance
    floor = pit_floor(View(voxels, entrance, PIT_VIEW_RADIUS), entrance)
    stepped = floor is not None and goto(client, *floor, timeout=60, tolerance=0.8) and _at_cell(client, floor)
    if floor is not None:
        print(f"IRON SUPPLY: the entrance {entrance} is on the rim of an open pit; "
              + (f"the descent now starts on its floor at {floor}" if stepped else f"could not step down to {floor}"))
    if not stepped:
        return entrance
    rec["entrance"] = list(floor)
    rec["entrance_moves"] = int(rec.get("entrance_moves", 0) or 0) + 1
    return floor


# -- the trip ---------------------------------------------------------------
def _supply_chest(state: Any) -> Optional[Tuple[int, int, int]]:
    custom = getattr(state, "custom_data", {}) or {}
    structures = custom.get("structures", {}) if isinstance(custom, dict) else {}
    for name in ("starter_house", "bootstrap_base"):
        chest = (structures.get(name) or {}).get("supply_chest") if isinstance(structures, dict) else None
        if isinstance(chest, (list, tuple)) and len(chest) == 3:
            return tuple(int(v) for v in chest)
    return None


def has_iron_tier_pickaxe(client: Any) -> bool:
    """A carried iron-or-better pickaxe with more than the return reserve left."""
    from ..common.tunnel_miner import IRON_TIER_PICKAXES, PICKAXE_RETURN_RESERVE
    from .weapon_upkeep import _durable, _entries

    return any(item.get("id") in IRON_TIER_PICKAXES and _durable(item, PICKAXE_RETURN_RESERVE)
               for item in _entries(client))


def _has_stick_wood(client: Any) -> bool:
    """One full stick recipe, using only families the plank crafter accepts."""
    from ..common.inventory import _PLANK_WOODS
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..inventory_evidence import _carried_slots

    try:
        entries = _carried_slots(client.transport.dispatch("get_inventory", {})) or []
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False
    planks = {f"minecraft:{wood}_planks" for wood in _PLANK_WOODS}
    logs = {f"minecraft:{wood}_log" for wood in _PLANK_WOODS}
    return (sum(i["count"] for i in entries if i["id"] == "minecraft:stick") >= 2
            or sum(i["count"] for i in entries if i["id"] in planks) >= 2
            or any(i["count"] and i["id"] in logs for i in entries))


def _stock_pickaxe_materials(client: Any, state: Any) -> None:
    """Smelt carried raw iron, then fetch ingots and planks from home storage.

    Live A1 2026-12-11: trips set out with 2 ingots beside 8-15 raw iron (the
    smelt after a trip needs a verified return) and with one stick, no
    planks, while about 380 planks sat in the home chests.
    """
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.resources import PLANK_ITEMS
    from .armor_recovery import _home, _smelt_raw_iron

    anchor = _home(state)
    if _count(client, IRON_INGOT) < IRON_PICKAXE_MIN_INGOTS <= _count(client, IRON_INGOT) + _count(client, RAW_IRON):
        _smelt_raw_iron(client, state)
    short = IRON_PICKAXE_MIN_INGOTS - _count(client, IRON_INGOT)
    if anchor is None:
        return
    if 0 < short <= banked_iron(client, state):
        withdraw_from_home_containers(
            client, state, IRON_INGOT, IRON_PICKAXE_MIN_INGOTS,
            origin=anchor, radius=float(BANK_RADIUS), max_vertical=8.0, recovery=True,
        )
    if _count(client, IRON_INGOT) < IRON_PICKAXE_MIN_INGOTS:
        return
    for plank in PLANK_ITEMS:
        if _has_stick_wood(client):
            return
        withdraw_from_home_containers(
            client, state, plank, 2, origin=anchor, radius=32.0, max_vertical=8.0, recovery=True,
        )


def _ensure_iron_pickaxe(client: Any, state: Any) -> str:
    """At home before a trip: make an iron pickaxe when none is carried."""
    from ..common.inventory import craft
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    if has_iron_tier_pickaxe(client):
        return ""
    _stock_pickaxe_materials(client, state)
    # Never without sticks or wood carried: crafting would otherwise go out
    # to gather wood before the trip.
    if _count(client, IRON_INGOT) < IRON_PICKAXE_MIN_INGOTS or not _has_stick_wood(client):
        return ""
    try:
        if craft(client, IRON_PICKAXE, 1) and has_iron_tier_pickaxe(client):
            return "crafted an iron pickaxe"
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"IRON SUPPLY: could not craft an iron pickaxe ({exc})")
    return ""


def _bank(client: Any, state: Any) -> int:
    """Keep an armour set carried; put the rest in the home chest."""
    chest = _supply_chest(state)
    from .iron_preparation import deposit_allowed
    if chest is None or _count(client, IRON_INGOT) <= CARRY_RESERVE or not deposit_allowed(client, state, chest, {IRON_INGOT}):
        return 0
    from ..common.inventory import deposit_excess_to_chest

    before = _count(client, IRON_INGOT)
    try:
        deposit_excess_to_chest(
            client, chest, deposit_items={IRON_INGOT}, retain_counts={IRON_INGOT: CARRY_RESERVE}, state=state,
        )
    except Exception as exc:
        print(f"IRON SUPPLY: banking failed ({exc})")
    return max(0, before - _count(client, IRON_INGOT))


HOME_RANGE = 4.0


def _near(client: Any, anchor: Tuple[int, int, int], distance: float) -> bool:
    from math import hypot

    position = _live(client).get("block_position") or {}
    try:
        return (hypot(float(position["x"]) - anchor[0], float(position["z"]) - anchor[2]) <= distance
                and abs(float(position["y"]) - anchor[1]) <= 2)
    except (KeyError, TypeError, ValueError):
        return False


def _home_cell_fits(client: Any, anchor: Tuple[int, int, int]) -> Optional[bool]:
    """Whether a player fits in the anchor cell; None while it is unreadable."""
    from ..common.escape_recovery import _passable

    x, y, z = anchor
    floor, feet, head = (_block(client, x, y + dy, z) for dy in (-1, 0, 1))
    if any(block in ("", "minecraft:void_air") for block in (floor, feet, head)):
        return None
    solid_floor = not _passable(floor) and floor not in ("minecraft:water", "minecraft:lava")
    return solid_floor and _passable(feet) and _passable(head)


def _walk_home(client: Any, anchor: Tuple[int, int, int]) -> bool:
    """Reach home for storage preparation, routing around water.

    Normally that means the anchor cell itself: a bot below the house must
    climb out exactly and never count a cave under the floor as home. But the
    anchor is a remembered cell, not a promise that a player still fits there.
    Live A1's (-411,79,-12) ended up inside the starter house under a crafting
    table, so the exact goal stalled within seconds 70-100 times a day
    (2026-11-29..12-04) and almost no trip started. When the cell provably
    cannot hold a player, any stand within ``HOME_RANGE`` is home.

    The same walk once crossed a lake from a relocation column; a drowned
    attacked mid-swim and the bot sank.
    """
    from ..common.navigation import goto, recovery_navigation_defense
    from ..common.water_hazards import avoiding_water

    @avoiding_water
    def walk(_client: Any, **goal: Any) -> bool:
        return bool(goto(_client, *anchor, timeout=300,
                         on_defense=lambda: recovery_navigation_defense(_client), **goal))

    if _home_cell_fits(client, anchor) is not False:
        if walk(client, tolerance=2.0) and _near(client, anchor, HOME_RANGE):
            return True
        # Far-away chunks read as unknown; the walk may have loaded the house.
        if getattr(client, "_last_navigation_survival_abort", False) or _home_cell_fits(client, anchor) is not False:
            return False
    return walk(client, tolerance=HOME_RANGE, radius=int(HOME_RANGE)) and _near(client, anchor, HOME_RANGE)


def _at_cell(client: Any, target: Tuple[int, int, int]) -> bool:
    position = _live(client).get("block_position") or {}
    try:
        return tuple(int(float(position[axis])) for axis in ("x", "y", "z")) == target
    except (KeyError, TypeError, ValueError):
        return False


def _make_room(client: Any, state: Any) -> int:
    """Bank clutter in the home chest so a trip never starts with a full pack."""
    from ..common.inventory import deposit_excess_to_chest
    from ..common.tunnel_miner import DIGGING_JUNK, free_slots
    from .iron_preparation import deposit_allowed

    chest = _supply_chest(state)
    if chest is None:
        return 0
    try:
        if free_slots(client) >= ROOM_WANTED:
            return 0
        if not deposit_allowed(client, state, chest):
            return 0
    except Exception:
        return 0
    try:
        # Mining rubble is safe to bank, and can otherwise occupy a slot for
        # every block type collected on prior trips before preparation runs.
        moved = deposit_excess_to_chest(
            client, chest, deposit_items=set(CLUTTER) | set(DIGGING_JUNK),
            retain_counts={"minecraft:cobblestone": 64}, state=state,
        )
    except Exception as exc:
        print(f"IRON SUPPLY: could not bank clutter ({exc})")
        return 0
    print(f"IRON SUPPLY: banked {max(0, moved)} stack(s) of clutter to make room")
    return max(0, int(moved or 0))


def _schedule(rec, now, ok, kind, retry_after):
    failures, retry = ("gold_failures", "gold_retry") if kind == "gold" else ("failures", "next_trip")
    streak = 0 if ok else int(rec.get(failures, 0) or 0) + 1
    rec[failures] = streak
    rec[retry] = now + (SUCCESS_REST if ok else retry_after or FAIL_BACKOFF[min(streak - 1, len(FAIL_BACKOFF) - 1)])


@dataclass
class _TripObservation:
    """One terminal event, including attempts refused before a miner exists."""

    started_at: float = field(default_factory=time.time)
    started_ns: int = field(default_factory=time.monotonic_ns)
    kind: Optional[str] = None
    stats: Any = None
    mine_stop: str = ""
    returned: Optional[bool] = None
    raw_before: Optional[int] = None
    raw_after: Optional[int] = None

    @staticmethod
    def _reason(message: str) -> str:
        # Bridge and settings errors may append an untrusted exception message.
        return message.partition(": ")[0][:200]

    def emit(self, success: bool, stop_reason: str, *, interrupted: bool = False) -> None:
        try:
            from .. import observability

            ores = dict(self.stats.ores_dug) if self.stats else {}
            if not interrupted and self.returned is False and stop_reason != "died":
                stop_reason = self.stats.retreat_reason or "return route not verified"
            observability.emit_event(
                "mining_trip", started_at=self.started_at, ended_at=time.time(),
                duration_ms=round((time.monotonic_ns() - self.started_ns) / 1_000_000, 3),
                kind=self.kind, success=success, moves=self.stats.moves if self.stats else 0,
                torches_placed=getattr(self.stats, "torches", 0),
                path_light_checks=getattr(self.stats, "path_light_checks", {}),
                raw_before=self.raw_before, raw_after=self.raw_after,
                ores_dug=sum(ores.values()), ores_by_block=ores, stop_reason=self._reason(stop_reason),
                mining_stop_reason=self._reason(self.mine_stop) or None, returned=self.returned,
            )
        except Exception:
            pass  # Diagnostics must never mask a survival exception or change a result.


def run_supply_trip(client: Any, state: Any, *, now: Optional[float] = None,
                    expected: Optional[OpportunityKind] = None, stock=None) -> Tuple[bool, str, int, int]:
    """One bounded trip. Returns the scheduler's (success, detail, before, after)."""
    requested = {OpportunityKind.GOLD_TRIP: "gold", OpportunityKind.IRON_REFILL: "iron"}.get(expected)
    trip = _TripObservation(kind=requested)
    try:
        result = _run_supply_trip(client, state, trip, now=now, stock=stock)
    except BaseException as exc:
        trip.emit(False, type(exc).__name__, interrupted=True)
        raise
    trip.emit(result[0], trip.mine_stop or result[1])
    if requested is not None:
        return result[0], result[1], trip.raw_before or 0, trip.raw_after or 0
    return result


def _run_supply_trip(client: Any, state: Any, trip: _TripObservation, *, now: Optional[float], stock=None):
    from ..common.navigation import goto
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..common.tunnel_miner import MineAbort, TunnelMiner, route_travel_seconds, saved_route
    from .armor_recovery import _home, _smelt_raw_iron
    from .mining_checkpoint import checkpoint_progress

    current = time.time() if now is None else float(now)
    rec = _record(state)
    before = iron_stock(client, state) if stock is None else stock
    if trip.kind is not None and (trip.kind == "gold") != (before >= LOW_STOCK):
        return False, "stock changed before departure", 0, 0
    trip.kind = "gold" if before >= LOW_STOCK else "iron"
    rec["last_attempt"] = current
    anchor = _home(state)

    def done(ok: bool, detail: str, *, retry_after: Optional[float] = None):
        _schedule(rec, current, ok, trip.kind, retry_after)
        after = iron_stock(client, state)
        print(f"IRON SUPPLY: {detail} (stock {before}->{after})")
        return ok, detail, before, after

    if anchor is not None and not _near(client, anchor, HOME_RANGE):
        # Storage preparation needs actual home arrival, even after a short flee.
        if not _walk_home(client, anchor):
            return done(False, "could not get home to start a mining trip", retry_after=600.0)
    _make_room(client, state)
    from .iron_preparation import prepare_iron_inventory

    if reason := prepare_iron_inventory(client, state):
        return done(False, reason, retry_after=600.0)
    if trip.kind == "gold" and _gold_pickaxe_ready(client) is None:
        return done(False, "gold trip pickaxe durability unverified", retry_after=600.0)
    if made := _ensure_iron_pickaxe(client, state):
        print(f"IRON SUPPLY: {made}")
    if _count(client, TORCH) < MIN_TORCHES and anchor is not None and current >= float(rec.get("torch_retry", 0) or 0):
        from .base_lighting import ensure_torches

        rec["torch_retry"] = current + TORCH_RETRY_SECONDS  # never loop on this
        try:
            ensure_torches(client, state, WANT_TORCHES, anchor)
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            print(f"IRON SUPPLY: could not make torches ({exc})")
    if trip.kind == "gold" and not _gold_pickaxe_ready(client):
        return done(False, "gold requires a durable iron-tier pickaxe", retry_after=600.0)
    lit = _count(client, TORCH) >= MIN_TORCHES
    saved_spine = rec.get("spine", [])
    if not lit and saved_spine and min(c[1] for c in saved_spine) < saved_spine[0][1] - 12:
        # The miner refuses deep unlit work. Do not spend the entire trip
        # walking down a saved route whose prerequisite is still missing.
        rec["torch_retry"] = min(float(rec.get("torch_retry", current) or current), current + 600.0)
        return done(False, "deep saved mine needs torches before descent; route preserved", retry_after=600.0)
    if not lit:
        print("IRON SUPPLY: no torches; running a shorter dark trip")
    entrance = rec.get("entrance")
    entrance = tuple(entrance) if isinstance(entrance, (list, tuple)) and len(entrance) == 3 else choose_entrance(client, state)
    if entrance is None:
        return done(False, "no safe surface entrance near the base")
    from ..common.house_door_travel import prepare_house_door_for_departure

    if not prepare_house_door_for_departure(client, state, anchor):
        return done(False, "saved-house doorway is not safe for mine travel", retry_after=600.0)
    rec["entrance"] = list(entrance)
    spine: List[Tuple[int, int, int]] = [tuple(c) for c in rec.get("spine", [])] or [entrance]
    if spine[0] != entrance:
        # Reaching an underground first step means an overland walk, often
        # through a cave. A route must begin where the bot can walk in.
        print(f"IRON SUPPLY: saved route starts at {spine[0]}, not the entrance {entrance}; "
              "digging a fresh descent from the entrance")
        rec["route_resets"] = int(rec.get("route_resets", 0) or 0) + 1
        spine = [entrance]
    from ..common.tunnel_travel_defense import intact_route_start

    start = intact_route_start(spine, lambda cell: _block(client, *cell))
    skipped = spine[:start]  # kept in the saved route: the entrance stays its start
    if start:
        # Walk to the intact part; the entrance height still anchors the miner.
        print(f"IRON SUPPLY: saved route lost its floor near the entrance; starting at step {start} {spine[start]}")
        spine = spine[start:]
    if (
        not goto(client, *spine[0], timeout=150, tolerance=0.8)
        or not _at_cell(client, spine[0])
    ):
        rec["approach_failures"] = int(rec.get("approach_failures", 0) or 0) + 1
        # Interrupted travel does not establish bad terrain or depleted ore.
        # Retain the proven route; fresh navigation/terrain checks still gate it.
        return done(False, "could not reach the mine entrance", retry_after=600.0)
    rec["approach_failures"] = 0
    if spine == [entrance]:
        # A fresh descent: an entrance left on the rim of a pit cannot start
        # one, because the open pit below reads as a cave.
        entrance = _settle_into_pit(client, rec, entrance)
        spine = [entrance]

    from ..common.piglin_ward import GOLD_ORES, gold_wanted, stock_ward

    miner = TunnelMiner(
        client, surface_y=entrance[1],
        deadline=time.monotonic() + route_travel_seconds(spine),
        spine=spine, entrance=entrance, min_y=MIN_Y,
        patience=12.0 if lit else DARK_PATIENCE,
        on_progress=checkpoint_progress(client, state, rec),
        # Gold ore seen on the way is dug while the piglin ward is short,
        # and only with an iron-tier pickaxe: stone gets nothing from it.
        extra_ores=GOLD_ORES if has_iron_tier_pickaxe(client) and gold_wanted(client, state) else frozenset(),
    )
    trip.stats = miner.stats
    from ..common.inventory import count_item
    from ..common.piglin_ward import RAW_GOLD

    raw_start = count_item(client, RAW_IRON)
    # A gold trip mines a full trip's iron as it searches; a refill stops at
    # the target.
    gold_trip = before >= LOW_STOCK
    trip.raw_before = count_item(client, RAW_GOLD) if gold_trip else raw_start
    if gold_trip:
        rec["gold_next"] = current + GOLD_TRIP_REST
    goal = raw_start + (MAX_RAW_PER_TRIP if gold_trip else max(1, min(MAX_RAW_PER_TRIP, TARGET_STOCK - before)))
    reason = ""
    try:
        miner.descend(spine)
        miner.check()  # expired/unsafe travel cannot renew the work deadline
        miner.deadline = time.monotonic() + (TRIP_SECONDS if lit else DARK_TRIP_SECONDS)
        reason = miner.mine(goal, lambda: _count(client, RAW_IRON))
    except MineAbort as abort:
        reason = abort.reason
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    finally:
        rec["spine"] = saved_route(skipped + list(miner.trail))
    trip.mine_stop = reason or "done"
    returned = reason != "died" and miner.retreat()
    trip.returned = returned
    raw_end = count_item(client, RAW_IRON)
    trip.raw_after = count_item(client, RAW_GOLD) if gold_trip else raw_end
    mined = max(0, raw_end - raw_start)
    if mined:
        rec["dry_trips"] = 0
    elif reason == "no reachable iron":
        # Only a completed search with no reachable ore says anything about
        # geology. Inventory pressure and failed tunnel navigation are
        # operational failures; they must not retire a proven entrance.
        rec["dry_trips"] = int(rec.get("dry_trips", 0) or 0) + 1
        if rec["dry_trips"] >= 3:
            rec.setdefault("bad_entrances", []).append(list(entrance))
            for stale in ("entrance", "spine", "dry_trips"):
                rec.pop(stale, None)
    smelted = _smelt_raw_iron(client, state) if mined and returned else 0
    banked = _bank(client, state) if smelted else 0
    ward = stock_ward(client, state) if returned else ""
    return_detail = "" if returned else "; return route not verified, raw iron retained"
    gold_detail = f"; dug {miner.stats.extra_ores} gold ore" if miner.stats.extra_ores else ""
    detail = (f"mined {mined} raw iron ({reason or 'done'}); smelted {smelted}; banked {banked}; "
              f"{miner.stats.moves} tunnel moves{gold_detail}{'; ' + ward if ward else ''}{return_detail}")
    return done(trip.raw_after > trip.raw_before and returned, detail,
                retry_after=600.0 if reason != "no reachable iron" else None)


__all__ = [
    "GOLD_TRIP_REST", "LOW_STOCK", "banked_iron", "choose_entrance", "gold_trip_due", "iron_stock",
    "run_supply_trip", "supply_due", "select_mining_job", "run_mining_job",
]
