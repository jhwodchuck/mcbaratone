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

from ..observability import emit_diagnostic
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
LURE_RISE = 24.0
#: Only extend the search to complete a breeding pair.
MATE_RADIUS = 160.0
MATE_RISE = 48.0
MATE_SCAN = 180  # horizontal range, climb and gate-to-center offset
#: Tempted animals follow from about ten blocks; past this one is lost.
TEMPT_RANGE = 9.0
#: Walk on only while the animal is this close behind.
FOLLOW_GAP = 3.5
FOLLOW_WAIT = 10.0
STEP = 2.5
MAX_RECOVERIES = 3
MAX_LEAD_STEPS = 84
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
TEND_SOON = 90.0
TEND_IDLE = 300.0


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


def census(client: Any, origin: Position, size: int, *, mate_family: Optional[str] = None
           ) -> Tuple[Dict[str, List[dict]], Dict[str, List[dict]]]:
    """``(penned, wild)`` animals by kind; wild ones are adults near the pen, nearest first."""
    from ..common.combat import get_nearby_entities
    from ..common.pen_guard import inside

    kinds = {family for family, _food in FAMILIES}
    middle = (origin[0] + size / 2, origin[1] + 1, origin[2] + size / 2)
    penned: Dict[str, List[dict]] = {}
    wild: Dict[str, List[Tuple[float, dict]]] = {}
    candidates = []
    for entity in get_nearby_entities(client, MATE_SCAN, raise_on_error=True):
        family = normalize_mob_type(entity.get("type"))
        position = _pos(entity) if family in kinds else None
        if position is None:
            continue
        if inside(origin, size, entity, ring=True):
            penned.setdefault(family, []).append(entity)
        elif entity.get("is_baby") is False:
            candidates.append((family, entity, position))
    # A scouting pass can lose sight of the penned adult. Its family is
    # supplied from the census beside the closed gate in that case.
    for family, entity, position in candidates:
        adults = len(_adults(penned.get(family, [])))
        mate = adults == 1 or (family == mate_family and adults == 0)
        far = math.hypot(position[0] - middle[0], position[2] - middle[2])
        if far <= (MATE_RADIUS if mate else LURE_RADIUS) and -16 <= position[1] - middle[1] <= (
                MATE_RISE if mate else LURE_RISE):
            wild.setdefault(family, []).append((far, entity))
    return penned, {family: [e for _far, e in sorted(found, key=lambda pair: pair[0])]
                    for family, found in wild.items()}


def _adults(animals: Sequence[dict]) -> List[dict]:
    return [animal for animal in animals if not animal.get("is_baby", False)]


def _find(client: Any, entity_id: Any, radius: int = 24) -> Optional[dict]:
    from ..common.combat import get_nearby_entities

    return next((e for e in get_nearby_entities(client, radius) if e.get("id") == entity_id), None)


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
    def priority(pair):
        candidates = wild.get(pair[0]) or []
        distance = float(candidates[0].get("distance", math.inf)) if candidates else math.inf
        return len(_adults(penned.get(pair[0], []))) != 1, distance

    order = sorted(FAMILIES, key=priority)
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

def _gate(client: Any, cell: Position):
    try:
        block = client.transport.dispatch("get_block", dict(zip(("x", "y", "z"), cell)))
    except Exception:
        return None
    block = block.get("data", block) if isinstance(block, Mapping) else {}
    opened = (block.get("state") or {}).get("open") if isinstance(block.get("state"), Mapping) else None
    if not str(block.get("id", "")).endswith("_fence_gate") or opened not in (True, False, "true", "false"):
        return None
    return block["id"], opened in (True, "true")


def _gate_open(client: Any, cell: Position) -> Optional[bool]:
    gate = _gate(client, cell)
    return gate[1] if gate else None


def _put_food_away(client: Any) -> bool:
    """Hold a tool: a tempted animal stops following, and a click opens a gate."""
    from ..common.house_door_travel import _safe_tool_slot

    return _safe_tool_slot(client) is not None


def set_gate(client: Any, cell: Position, want_open: bool, *, keep_hand: bool = False) -> bool:
    """One aimed click, then watch the gate; never a blind second toggle.

    ``keep_hand`` clicks with the food still held (the gate takes the click
    first), so an animal being led keeps following.
    """
    gate = _gate(client, cell)
    if gate is None:
        return False
    block, state = gate
    if state is want_open:
        return True
    if not keep_hand:
        _put_food_away(client)  # The guarded gate click also works without a spare tool.
    # A gate's outline is its centre plane, open or shut, so the centre is aimed at.
    client.transport.dispatch("close_screen", {})
    client.transport.dispatch("look_at", {"x": cell[0] + 0.5, "y": cell[1] + 0.5, "z": cell[2] + 0.5})
    time.sleep(0.2)
    try:
        client.transport.dispatch("interact_block", dict(
            zip("xyz", cell), expected_block=block, expected_dimension="minecraft:overworld",
            expected_state={"open": str(state).lower()}))
    except RuntimeError as exc:
        from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
        if isinstance(exc, (PlayerDeathDetected, SurvivalRecoveryRequired)):
            raise
        # Verify even if the click receipt was lost. Never retry blindly.
    for _ in range(10):
        if _gate_open(client, cell) is want_open:
            return True
        time.sleep(0.15)
    return False


def _stands(origin: Position, size: int, gate: Position) -> Tuple[Position, Position, Position]:
    """``(outside the gate, just inside it, deep in the yard)``."""
    gx, gy, gz = gate
    return (gx, gy, gz - 1), (gx, gy, gz + 1), (gx, gy, origin[2] + size - 3)


def _in_yard(client: Any, origin: Position, size: int) -> bool:
    from ..common.pen_guard import inside

    me = _me(client)
    return me is not None and inside(origin, size, {"x": me[0], "y": me[1], "z": me[2]}, ring=True)


def leave_pen(client: Any, origin: Position, size: int, gate: Position) -> bool:
    """Walk out with the food put away, and shut the gate behind."""
    from ..common.navigation import goto

    outside, near, _deep = _stands(origin, size, gate)
    _put_food_away(client)
    here = _me(client)
    if here is None:
        return False
    if _in_yard(client, origin, size):
        goto(client, *near, timeout=20, tolerance=1.0)
        set_gate(client, gate, True)
        goto(client, *outside, timeout=20, tolerance=0.65, check_interval=0.25)
    elif _gap(here, outside) > 2.5:
        goto(client, *outside, timeout=30, tolerance=0.65, check_interval=0.25)
    shut = set_gate(client, gate, False)
    me = _me(client)
    return bool(shut and me and me[2] < gate[2] and _gap(me, outside) < 3)


def _enter(client: Any, origin: Position, size: int, gate: Position, *, keep_hand: Optional[str] = None) -> bool:
    from ..common.navigation import goto

    outside, _near, deep = _stands(origin, size, gate)
    me = _me(client)
    if me is None or _gap(me, outside) > 2.5:
        goto(client, *outside, timeout=60, tolerance=1.0)
    if keep_hand and not _hold(client, keep_hand):
        return False
    if not set_gate(client, gate, True, keep_hand=bool(keep_hand)):
        return False
    goto(client, *deep, timeout=20, tolerance=1.0)
    return _in_yard(client, origin, size)


# --- the work ---------------------------------------------------------------------

def _hold(client: Any, food: str) -> bool:
    from ..common.inventory import select_item

    return bool(select_item(client, food, allow_swap=True))


def _waypoints(start, origin, size, outside):
    """Follow the outside of the fence to its north entrance.

    A direct column goal through the back of a shut pen would make
    Baritone detour farther than an animal can follow.
    """
    ox, _, oz = origin
    x, _, z = start[:3]
    if z >= oz and (x < ox or x >= ox + size or z >= oz + size):
        side = ox - 2 if x < ox + size / 2 else ox + size + 1
        if z >= oz + size and ox <= x < ox + size:
            yield (side, outside[1], oz + size + 1)
        yield (side, outside[1], outside[2])
    yield outside


def lure(client: Any, origin: Position, size: int, gate: Position, food: str, animal: dict) -> Tuple[bool, str]:
    """Lead ``animal`` into the pen with ``food`` in hand; the caller leaves and shuts the gate."""
    from ..common.navigation import goto, goto_xz
    from ..common.pen_guard import inside

    kind = normalize_mob_type(animal.get("type"))
    outside, _near, _deep = _stands(origin, size, gate)
    start = _pos(animal)
    if start is None or not _hold(client, food):
        return False, f"could not hold {food.split(':')[-1]} up to the {kind}"

    from .pen_scout import _clear, _safe

    distant = (_gap(start, outside) > LURE_RADIUS or start[1] - outside[1] > LURE_RISE)
    if distant and not _clear(client):
        return False, f"waiting for safe daylight to approach a distant {kind}"

    def approach(target, timeout, outbound=False):
        from .storehouse import _unsafe_stop

        client._last_navigation_outcome = None
        reached = goto(client, *map(math.floor, target), timeout=timeout, tolerance=2.0, radius=1,
                       route_guard=_safe if distant and outbound else lambda live: live.get("health", 0) >= MIN_HEALTH)
        return reached or not _unsafe_stop(client)

    spot = start
    for _try in range(APPROACH_TRIES):
        if not approach(spot, 45, outbound=True):
            return False, f"unsafe or unverified approach to the {kind}"
        me, current = _me(client), _find(client, animal.get("id"), MATE_SCAN)
        spot = None if current is None else _pos(current)
        if me is None or spot is None:
            return False, f"lost sight of the {kind}"
        if me[3] < MIN_HEALTH:
            return False, f"health fell to {me[3]:.0f} while approaching the {kind}"
        if _gap(me, spot) <= CATCH_UP:
            break
    else:
        return False, f"could not catch up with the {kind} ({_gap(me, spot):.0f} m off)"

    def following(limit: float) -> Tuple[Optional[dict], str]:
        if not _hold(client, food):
            return None, f"could not keep holding food for the {kind}"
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

    def within_range(state: dict) -> bool:
        # A short XZ goal can require a long detour around a pit. Stop the
        # walk while the animal is still close enough to catch up.
        pos = _pos(state.get("position") or state.get("block_position") or {})
        here = _pos(_find(client, animal["id"]) or {})
        return (pos is not None and here is not None and state.get("health", 0) >= MIN_HEALTH
                and _gap(pos, here) <= TEMPT_RANGE - 1)

    waypoints = list(_waypoints(spot, origin, size, outside))
    recoveries = stalls = 0
    scale = max(1.0, min(_gap(outside, spot), MATE_SCAN) / LURE_RADIUS)
    deadline = time.monotonic() + 240 * scale
    for _step in range(math.ceil(MAX_LEAD_STEPS * scale)):
        if time.monotonic() >= deadline:
            return False, f"timed out leading the {kind}"
        current, why = following(FOLLOW_GAP)
        if current is None:
            me = _me(client)
            spot = _pos(_find(client, animal.get("id")) or {})
            gap = _gap(me, spot) if me and spot else None
            retry = (gap is not None and me[3] >= MIN_HEALTH and recoveries < math.ceil(MAX_RECOVERIES * scale)
                     and gap > FOLLOW_GAP and "stopped following" in why)
            emit_diagnostic("pen_lead", family=kind, step=_step, gap_m=gap, reason=why, recovery=retry)
            if not retry:
                return False, f"{why} after {_step} step(s)"
            recoveries += 1
            if not approach(spot, 15):
                return False, f"unsafe or unverified reapproach to the {kind}"
            continue
        me = _me(client)
        if me is None:
            return False, "player position unavailable during lead"
        target = waypoints[0]
        left = math.hypot(target[0] + 0.5 - me[0], target[2] + 0.5 - me[2])
        if len(waypoints) > 1 and left < 0.85:
            waypoints.pop(0)
            continue
        if len(waypoints) == 1 and left <= 0.85 and abs(me[1] - outside[1]) < 1.5:
            break
        if left < 0.1:
            return False, "animal lead reached the gate column at the wrong height"
        stride = min(STEP if not recoveries else 1.8, left) / left
        _hold(client, food)  # Baritone may have swapped the held slot
        client._last_navigation_outcome = None
        goto_xz(client, int(math.floor(me[0] + (target[0] + 0.5 - me[0]) * stride)),
                int(math.floor(me[2] + (target[2] + 0.5 - me[2]) * stride)), timeout=10, tolerance=0.7,
                check_interval=0.25, route_guard=within_range)
        end = _me(client)
        stalls = stalls + 1 if not end or _gap(me, end) < 0.5 else 0
        if (stalls >= 3 or getattr(client, "_last_navigation_survival_abort", False)
                or client._last_navigation_outcome == "defense_abort"):
            return False, f"unsafe or blocked while leading the {kind} after {_step + 1} step(s)"
    else:
        return False, f"the {kind} was too far from the pen to lead in"
    if not _enter(client, origin, size, gate, keep_hand=food):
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
    if not set_gate(client, gate, False):
        return False, "gate did not close before feeding"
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
    if not set_gate(client, gate, False):
        return False, "gate did not close before culling"
    animals = census(client, origin, size)[0].get(family, [])
    before = len(animals)
    adults = _adults(animals)
    target = next((a for a in adults if a.get("id") == animal.get("id")), None)
    if target is None or len(adults) <= KEEP_ADULTS:
        return False, "adult stock or target changed before culling"
    spot = _pos(target)
    safe_combat(client, int(target["id"]), retreat_health=MIN_HEALTH, max_duration=20, tracking_radius=16,
                purpose="pen_cull", target_metadata={"type": target.get("type", "")})
    if spot is not None:
        goto(client, int(spot[0] // 1), int(spot[1] // 1), int(spot[2] // 1), timeout=10, tolerance=0.75)
    remaining = census(client, origin, size)[0].get(family, [])
    if len(remaining) == before - 1 and all(a.get("id") != target["id"] for a in remaining):
        return True, f"culled a {family} for meat"
    return False, f"the {family} picked for culling is still alive"


def _food_ready(client: Any, state: Any):
    """``has_food(food, n)``: carry at least ``n``, topping up from home storage.

    Seeds missing from storage are gathered from grass, for a bounded minute.
    """
    from ..common.food_supply import _base_anchor
    from ..common.inventory import count_item

    def has_food(food: str, wanted: int) -> bool:
        # Leading never spends the carrot. A pair eats two, so reserve
        # 32 bread-equivalent meals before offering pig breeding.
        if food == "minecraft:carrot" and wanted == 2:
            from .end_readiness import CARROT_HUNGER, BREAD_HUNGER
            from .food_opportunity import BALANCED_PREPARED_FOOD_TARGET
            wanted += math.ceil(BALANCED_PREPARED_FOOD_TARGET * BREAD_HUNGER / CARROT_HUNGER)
        if count_item(client, food) >= wanted:
            return True
        anchor = _base_anchor(state)
        if anchor is not None:
            from ..common.home_respawn import withdraw_from_home_containers
            from .spent_gear import HOME_RADIUS, HOME_VERTICAL

            try:
                withdraw_from_home_containers(client, state, food, max(FOOD_CARRY, wanted), origin=anchor, radius=HOME_RADIUS,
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
    outside = _stands(origin, size, gate)[0]
    goto(client, *outside, timeout=60, tolerance=1.0)
    here = _me(client)
    if here is None or _gap(here, outside) > 3.5:
        return False, "could not verify the gate approach", 0, 0
    if not set_gate(client, gate, False):
        return False, "could not secure the gate before tending", 0, 0
    penned, wild = census(client, origin, size)
    before = sum(len(animals) for animals in penned.values())
    # Avoid repeatedly attempting one unreachable animal if another
    # adult of its kind is available. Keep a lone candidate eligible.
    for candidates in wild.values():
        candidates.sort(key=lambda a: a.get("id") == herd.get("failed_lead_id"))
    from .pen_scout import scout_mate

    scout_stop = scout_mate(client, origin, size, gate, herd, penned, wild)
    if scout_stop:
        return False, scout_stop, before, before
    plan, why = choose(penned, wild, bred_at, now, _food_ready(client, state))
    if plan is None:
        emit_diagnostic("pen_yield", action="inspect", before=before, after=before, gate_closed=True,
                        success=False, detail=why)
        return False, f"pen holds {before} animal(s); {why}", before, before
    action, family, food, animal = plan
    from ..common.inventory import count_item
    from ..common.pen_guard import inside

    meat = "minecraft:" + {"pig": "porkchop", "cow": "beef", "sheep": "mutton", "chicken": "chicken"}[family]
    initial = count_item(client, meat) if action == "cull" else 0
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
        try:
            shut = leave_pen(client, origin, size, gate)
        finally:
            client.transport.dispatch("cancel", {})
            client.transport.dispatch("chat", {"message": "#set allowBreak true"})
    final = census(client, origin, size)[0]
    after = sum(len(animals) for animals in final.values())
    previous_ids = {a.get("id") for a in penned.get(family, [])}
    arrivals = [a for a in final.get(family, []) if a.get("id") is not None
                and a["id"] not in previous_ids and inside(origin, size, a)]
    secured = len(arrivals) if shut else 0
    offspring = sum(a.get("is_baby") is True for a in arrivals) if shut and action == "breed" else 0
    collected = max(0, count_item(client, meat) - initial) if action == "cull" else 0
    progress = shut and done and (
        (action == "lure" and after > before and animal.get("id") in {a["id"] for a in arrivals})
        or (action == "breed" and after > before and offspring > 0)
        or (action == "cull" and after == before - 1))
    detail = f"pen holds {after} animal(s); {why}" + ("" if shut else "; exit or gate closure unverified")
    if done and not progress:
        detail += "; final herd change unverified"
    if action == "lure":
        herd["failed_lead_id"] = None if progress else animal.get("id")
    herd.update(last=detail, count=after, last_action=action)
    emit_diagnostic("pen_yield", action=action, family=family, before=before, after=after,
                    gate_closed=shut, secured=secured, success=progress, offspring=offspring,
                    meat_collected=collected, detail=detail)
    return progress, detail, before, after


__all__ = ["FAMILIES", "census", "choose", "cull", "leave_pen", "lure", "set_gate", "tend_pen"]
