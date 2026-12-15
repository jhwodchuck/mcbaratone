"""Stock the home pen and breed inside it.

A built pen is empty: animals have to be led in. Farm animals follow a
player holding their breeding food (pigs a carrot, cows and sheep wheat,
chickens seeds) from up to about ten blocks, and stop following once the
food is put away. One pass does one thing:

* **cull** one adult of a kind that has filled its places, never below
  ``KEEP_ADULTS`` adults, so the pen goes on yielding meat; or
* **breed** two penned adults of one kind when the breeding cool-down is up
  and the pen has room, waiting for the calf; or
* **lure** one wild adult in, while no kind in the pen has a breeding pair:
  walk up to it with the food in hand, lead it to the gate in short legs,
  wait whenever it lags, walk deep into the pen, then put the food away.

Every pass walks back out and leaves the gate shut, whatever went wrong.
Baritone may not break blocks meanwhile, so it never cuts through the fence.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..common.combat_targeting import normalize_mob_type

Position = Tuple[int, int, int]

#: Kinds kept, in order of preference, with the food that leads and breeds them.
FAMILIES: Tuple[Tuple[str, str], ...] = (
    ("pig", "minecraft:carrot"),
    ("cow", "minecraft:wheat"),
    ("sheep", "minecraft:wheat"),
    ("chicken", "minecraft:wheat_seeds"),
)
#: Wild animals farther than this from the pen's middle are not led in. Live A1
#: 2026-12-14: the only farm animal in sight was a pig 103 m off, 12 blocks uphill.
LURE_RADIUS = 112.0
#: Wild animals this far above or below the pen floor are on a cliff or in a cave.
LURE_RISE = 16.0
#: Tempted animals follow from about ten blocks; past this one is lost.
TEMPT_RANGE = 9.0
#: Walk on only while the animal is this close behind.
FOLLOW_GAP = 3.5
FOLLOW_WAIT = 10.0
STEP = 4.0
MAX_LEAD_STEPS = 60
#: The walk out ends near where the animal stood when it was chosen; it wanders
#: meanwhile. Live A1 2026-12-15: 13 leads in a night ended 9-16 m short of the
#: animal before the first step. Close in on where it is now, a few times over.
CATCH_UP = 6.0
APPROACH_TRIES = 4
#: Room in a 5x5 yard: no kind is bred past FAMILY_CAP, nor the pen past PEN_CAP.
FAMILY_CAP = 6
#: A full kind is culled down to this many adults: a breeding pair and a spare.
KEEP_ADULTS = 3
PEN_CAP = 12
#: Minecraft parents cannot breed again for five minutes.
BREED_COOLDOWN = 330.0
FOOD_CARRY = 8
#: Seeds come from breaking grass when home storage has none. Live A1
#: 2026-12-14: a wild chicken was the only animal in reach and no home chest
#: held seeds, so the pen stayed empty all day. A drop is one in eight, so the
#: search is bounded rather than counted in blocks.
SEEDS = "minecraft:wheat_seeds"
SEED_GATHER_SECONDS = 60
#: A lead is abandoned below this health.
MIN_HEALTH = 12.0
#: Next pass: soon after progress, later when there was nothing to do.
TEND_SOON = 600.0
TEND_IDLE = 1800.0


# --- observing --------------------------------------------------------------------

def _pos(entity: Mapping[str, Any]) -> Optional[Tuple[float, float, float]]:
    from ..common.combat import entity_position

    value = entity_position(entity)
    try:
        return None if value is None else (float(value[0]), float(value[1]), float(value[2]))
    except (TypeError, ValueError):
        return None


def _me(client: Any) -> Optional[Tuple[float, float, float, float]]:
    """``(x, y, z, health)`` of the player, or None."""
    try:
        live = client.transport.dispatch("get_state", {})
        position = live.get("position") or live.get("block_position")
        return (float(position["x"]), float(position["y"]), float(position["z"]),
                float(live.get("health", 20.0) or 0.0))
    except Exception:
        return None


def _gap(a: Sequence[float], b: Sequence[float]) -> float:
    return math.dist((a[0], a[1], a[2]), (b[0], b[1], b[2]))


def census(client: Any, origin: Position, size: int) -> Tuple[Dict[str, List[dict]], Dict[str, List[dict]]]:
    """``(penned, wild)`` animals by kind; wild ones are adults near the pen, nearest first."""
    from ..common.combat import get_nearby_entities
    from ..common.pen_guard import inside

    kinds = {family for family, _food in FAMILIES}
    middle = (origin[0] + size / 2, origin[1] + 1, origin[2] + size / 2)
    penned: Dict[str, List[dict]] = {}
    wild: Dict[str, List[Tuple[float, dict]]] = {}
    for entity in get_nearby_entities(client, int(LURE_RADIUS) + 16):
        family = normalize_mob_type(entity.get("type"))
        position = _pos(entity) if family in kinds else None
        if position is None:
            continue
        if inside(origin, size, entity, ring=True):
            penned.setdefault(family, []).append(entity)
        elif not entity.get("is_baby", False) and abs(position[1] - middle[1]) <= LURE_RISE:
            far = math.hypot(position[0] - middle[0], position[2] - middle[2])
            if far <= LURE_RADIUS:
                wild.setdefault(family, []).append((far, entity))
    return penned, {family: [e for _far, e in sorted(found, key=lambda pair: pair[0])]
                    for family, found in wild.items()}


def _adults(animals: Sequence[dict]) -> List[dict]:
    return [animal for animal in animals if not animal.get("is_baby", False)]


def _find(client: Any, entity_id: Any) -> Optional[dict]:
    from ..common.combat import get_nearby_entities

    return next((e for e in get_nearby_entities(client, 24) if e.get("id") == entity_id), None)


# --- choosing ---------------------------------------------------------------------

def _cull(penned: Mapping[str, List[dict]], total: int) -> Optional[tuple]:
    """A full kind (or, in a full pen, the biggest) gives up an adult while it keeps a breeding stock."""
    full = [family for family, _food in FAMILIES if len(penned.get(family, [])) >= FAMILY_CAP]
    if not full and total >= PEN_CAP:
        full = sorted((family for family, _food in FAMILIES), key=lambda f: -len(_adults(penned.get(f, []))))[:1]
    for family in full:
        adults = _adults(penned.get(family, []))
        if len(adults) > KEEP_ADULTS:
            return "cull", family, None, adults[-1]
    return None


def choose(penned: Mapping[str, List[dict]], wild: Mapping[str, List[dict]],
           bred_at: Mapping[str, float], now: float, has_food) -> Tuple[Optional[tuple], str]:
    """``(("cull" | "breed" | "lure", family, food, animal), "")`` or ``(None, why not)``."""
    total = sum(len(animals) for animals in penned.values())
    culled = _cull(penned, total)
    if culled is not None:
        return culled, ""
    waiting = []
    for family, food in FAMILIES:
        herd = penned.get(family, [])
        if len(_adults(herd)) < 2 or len(herd) >= FAMILY_CAP or total >= PEN_CAP:
            continue
        if now - float(bred_at.get(family, 0) or 0) < BREED_COOLDOWN:
            waiting.append(family)
        elif has_food(food, 2):
            return ("breed", family, food, None), ""
        else:
            waiting.append(f"{family} (no {food.split(':')[-1]})")
    if any(len(_adults(penned.get(family, []))) >= 2 for family, _food in FAMILIES):
        return None, ("the pen's breeding pairs are resting: " + ", ".join(waiting) if waiting
                      else "the pen is full")
    # A lone penned adult needs a mate of its own kind first.
    order = sorted(FAMILIES, key=lambda pair: len(_adults(penned.get(pair[0], []))) != 1)
    hungry = []
    for family, food in order:
        if wild.get(family):
            if has_food(food, 1):
                return ("lure", family, food, wild[family][0]), ""
            hungry.append(f"{family} (no {food.split(':')[-1]})")
    if hungry:
        return None, "nothing to lead them with: " + ", ".join(hungry)
    return None, f"no wild pig, cow, sheep or chicken within {LURE_RADIUS:.0f} m of the pen"


# --- the gate ---------------------------------------------------------------------

def _gate_open(client: Any, cell: Position) -> Optional[bool]:
    try:
        block = client.transport.dispatch("get_block", dict(zip(("x", "y", "z"), cell)))
    except Exception:
        return None
    block = block.get("data", block) if isinstance(block, Mapping) else {}
    opened = (block.get("state") or {}).get("open") if isinstance(block.get("state"), Mapping) else None
    if not str(block.get("id", "")).endswith("_fence_gate") or opened not in (True, False, "true", "false"):
        return None
    return opened in (True, "true")


def _put_food_away(client: Any) -> bool:
    """Hold a tool: a tempted animal stops following, and a click opens a gate."""
    from ..common.house_door_travel import _safe_tool_slot

    return _safe_tool_slot(client) is not None


def set_gate(client: Any, cell: Position, want_open: bool, *, keep_hand: bool = False) -> bool:
    """One aimed click, then watch the gate; never a blind second toggle.

    ``keep_hand`` clicks with the food still held (the gate takes the click
    first), so an animal being led keeps following.
    """
    state = _gate_open(client, cell)
    if state is None:
        return False
    if state is want_open:
        return True
    if not keep_hand and not _put_food_away(client):
        return False
    # A gate's outline is its centre plane, open or shut, so the centre is aimed at.
    client.transport.dispatch("close_screen", {})
    client.transport.dispatch("look_at", {"x": cell[0] + 0.5, "y": cell[1] + 0.5, "z": cell[2] + 0.5})
    time.sleep(0.2)
    client.transport.dispatch("use_item", {"duration_ms": 0})
    for _ in range(10):
        if _gate_open(client, cell) is want_open:
            return True
        time.sleep(0.15)
    return False


def _stands(origin: Position, size: int, gate: Position) -> Tuple[Position, Position, Position]:
    """``(outside the gate, just inside it, deep in the yard)``."""
    gx, gy, gz = gate
    return (gx, gy, gz - 2), (gx, gy, gz + 1), (gx, gy, origin[2] + size - 3)


def _in_yard(client: Any, origin: Position, size: int) -> bool:
    from ..common.pen_guard import inside

    me = _me(client)
    return me is not None and inside(origin, size, {"x": me[0], "y": me[1], "z": me[2]}, ring=True)


def leave_pen(client: Any, origin: Position, size: int, gate: Position) -> bool:
    """Walk out with the food put away, and shut the gate behind."""
    from ..common.navigation import goto

    outside, near, _deep = _stands(origin, size, gate)
    _put_food_away(client)
    if _in_yard(client, origin, size):
        goto(client, *near, timeout=20, tolerance=1.0)
        set_gate(client, gate, True)
        goto(client, *outside, timeout=20, tolerance=1.0)
    elif _me(client) is not None and _gap(_me(client), outside) > 2.5:
        goto(client, *outside, timeout=30, tolerance=1.0)
    return set_gate(client, gate, False)


def _enter(client: Any, origin: Position, size: int, gate: Position, *, keep_hand: bool = False) -> bool:
    from ..common.navigation import goto

    outside, _near, deep = _stands(origin, size, gate)
    if _me(client) is None or _gap(_me(client), outside) > 2.5:
        goto(client, *outside, timeout=60, tolerance=1.0)
    if not set_gate(client, gate, True, keep_hand=keep_hand):
        return False
    goto(client, *deep, timeout=20, tolerance=1.0)
    return _in_yard(client, origin, size)


# --- the work ---------------------------------------------------------------------

def _hold(client: Any, food: str) -> bool:
    from ..common.inventory import select_item

    return bool(select_item(client, food, allow_swap=True))


def lure(client: Any, origin: Position, size: int, gate: Position, food: str, animal: dict) -> Tuple[bool, str]:
    """Lead ``animal`` into the pen with ``food`` in hand; the caller leaves and shuts the gate."""
    from ..common.navigation import goto, goto_xz
    from ..common.pen_guard import inside

    kind = normalize_mob_type(animal.get("type"))
    outside, _near, _deep = _stands(origin, size, gate)
    start = _pos(animal)
    if start is None or not _hold(client, food):
        return False, f"could not hold {food.split(':')[-1]} up to the {kind}"
    spot = start
    for _try in range(APPROACH_TRIES):
        goto(client, int(round(spot[0])), int(round(spot[1])), int(round(spot[2])), timeout=45, tolerance=2.0)
        me, current = _me(client), _find(client, animal.get("id"))
        spot = None if current is None else _pos(current)
        if me is None or spot is None:
            return False, f"lost sight of the {kind}"
        if _gap(me, spot) <= CATCH_UP:
            break
    else:
        return False, f"could not catch up with the {kind} ({_gap(me, spot):.0f} m off)"

    def following(limit: float) -> Tuple[Optional[dict], str]:
        _hold(client, food)  # Baritone may have swapped the held slot while walking
        waited = 0.0
        while True:
            me, current = _me(client), _find(client, animal.get("id"))
            if me is None or current is None or _pos(current) is None:
                return None, f"lost sight of the {kind}"
            if me[3] < MIN_HEALTH:
                return None, f"health fell to {me[3]:.0f} while leading the {kind}"
            gap = _gap(me, _pos(current))
            if gap <= limit:
                return current, ""
            if gap > TEMPT_RANGE or waited >= FOLLOW_WAIT:
                return None, f"the {kind} stopped following ({gap:.0f} m behind)"
            time.sleep(0.5)
            waited += 0.5

    for _step in range(MAX_LEAD_STEPS):
        current, why = following(FOLLOW_GAP)
        if current is None:
            return False, f"{why} after {_step} step(s)"
        me = _me(client)
        left = math.hypot(outside[0] + 0.5 - me[0], outside[2] + 0.5 - me[2])
        if left <= 1.5:
            break
        stride = min(STEP, left) / left
        _hold(client, food)  # Baritone may have swapped the held slot
        goto_xz(client, int(math.floor(me[0] + (outside[0] + 0.5 - me[0]) * stride)),
                int(math.floor(me[2] + (outside[2] + 0.5 - me[2]) * stride)), timeout=15, tolerance=1.0)
    else:
        return False, f"the {kind} was too far from the pen to lead in"
    if not _enter(client, origin, size, gate, keep_hand=True):
        return False, f"could not open the gate to lead the {kind} in"
    _hold(client, food)
    for _ in range(int(2 * FOLLOW_WAIT / 0.5)):
        current = _find(client, animal.get("id"))
        if current is not None and inside(origin, size, current):
            return True, f"led a {kind} into the pen"
        time.sleep(0.5)
    return False, f"the {kind} would not follow into the pen"


def breed(client: Any, origin: Position, size: int, gate: Position, family: str, food: str) -> Tuple[bool, str]:
    """Feed two penned adults inside the shut pen and wait for the calf."""
    from ..common.husbandry import CALF_WAIT, _approach_and_feed, _closest_pair

    if not _enter(client, origin, size, gate):
        return False, f"could not get into the pen to breed the {family}"
    set_gate(client, gate, False)  # nothing wanders out while they are fed
    penned, _wild = census(client, origin, size)
    before = len(penned.get(family, []))
    pair = _closest_pair(_adults(penned.get(family, [])))
    if pair is None:
        return False, f"fewer than two adult {family} in the pen"
    for number, animal in enumerate(pair[:2], start=1):
        fed, why = _approach_and_feed(client, animal, food, radius=12)
        if not fed:
            return False, f"could not feed {family} {number} of 2: {why}"
    _put_food_away(client)
    for _ in range(int(CALF_WAIT / 0.5) + 1):
        if len(census(client, origin, size)[0].get(family, [])) > before:
            return True, f"a {family} was born in the pen"
        time.sleep(0.5)
    return False, f"both {family} were fed but no calf appeared"


def cull(client: Any, origin: Position, size: int, gate: Position, family: str, animal: dict) -> Tuple[bool, str]:
    """Kill one penned adult inside the shut pen and pick up what it drops."""
    from ..common.combat import safe_combat
    from ..common.navigation import goto

    if not _enter(client, origin, size, gate):
        return False, f"could not get into the pen to cull a {family}"
    set_gate(client, gate, False)
    before = len(census(client, origin, size)[0].get(family, []))
    target = _find(client, animal.get("id")) or animal
    spot = _pos(target)
    safe_combat(client, int(target["id"]), retreat_health=MIN_HEALTH, max_duration=20, tracking_radius=16,
                purpose="pen_cull", target_metadata={"type": target.get("type", "")})
    if spot is not None:
        goto(client, int(spot[0] // 1), int(spot[1] // 1), int(spot[2] // 1), timeout=10, tolerance=0.75)
    if len(census(client, origin, size)[0].get(family, [])) < before:
        return True, f"culled a {family} for meat"
    return False, f"the {family} picked for culling is still alive"


def _food_ready(client: Any, state: Any):
    """``has_food(food, n)``: carry at least ``n``, topping up from home storage.

    Seeds missing from storage are gathered from grass, for a bounded minute.
    """
    from ..common.food_supply import _base_anchor
    from ..common.inventory import count_item

    def has_food(food: str, wanted: int) -> bool:
        if count_item(client, food) >= wanted:
            return True
        anchor = _base_anchor(state)
        if anchor is not None:
            from ..common.home_respawn import withdraw_from_home_containers
            from .spent_gear import HOME_RADIUS, HOME_VERTICAL

            try:
                withdraw_from_home_containers(client, state, food, FOOD_CARRY, origin=anchor, radius=HOME_RADIUS,
                                              max_vertical=HOME_VERTICAL, recovery=True)
            except Exception as exc:
                print(f"ANIMAL PEN: could not fetch {food} ({exc})")
        if food == SEEDS and count_item(client, food) < wanted:
            from ..common.farming import _gather_seeds
            from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

            try:
                _gather_seeds(client, wanted, timeout=SEED_GATHER_SECONDS)
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
            except Exception as exc:
                print(f"ANIMAL PEN: could not gather seeds from grass ({exc})")
            print(f"ANIMAL PEN: gathered seeds from grass: holding {count_item(client, food)}")
        return count_item(client, food) >= wanted

    return has_food


def tend_pen(client: Any, state: Any, origin: Position, size: int, gate: Position,
             record: dict, now: float) -> Tuple[bool, str, int, int]:
    """One pass: breed or lure; ``(progress, detail, penned before, penned after)``."""
    from ..common.navigation import goto

    herd = record.setdefault("herd", {})
    bred_at = herd.setdefault("bred_at", {})
    goto(client, *_stands(origin, size, gate)[0], timeout=60, tolerance=2.0)  # count from beside the pen
    penned, wild = census(client, origin, size)
    before = sum(len(animals) for animals in penned.values())
    plan, why = choose(penned, wild, bred_at, now, _food_ready(client, state))
    if plan is None:
        return False, f"pen holds {before} animal(s); {why}", before, before
    action, family, food, animal = plan
    client.transport.dispatch("chat", {"message": "#set allowBreak false"})
    try:
        if action == "cull":
            done, why = cull(client, origin, size, gate, family, animal)
        elif action == "breed":
            bred_at[family] = now
            done, why = breed(client, origin, size, gate, family, food)
        else:
            done, why = lure(client, origin, size, gate, food, animal)
    finally:
        shut = leave_pen(client, origin, size, gate)
        client.transport.dispatch("cancel", {})
        client.transport.dispatch("chat", {"message": "#set allowBreak true"})
    after = sum(len(animals) for animals in census(client, origin, size)[0].values())
    detail = f"pen holds {after} animal(s); {why}" + ("" if shut else "; the gate did not shut")
    herd["last"] = detail
    return after > before or (action == "cull" and done), detail, before, after


__all__ = ["FAMILIES", "census", "choose", "cull", "leave_pen", "lure", "set_gate", "tend_pen"]
