"""Animal husbandry - breeding a known herd for renewable food and leather.

The offline test world's spawn biome is animal-sparse, so hunting near base
starves the food/leather supply. Once a herd is located, breeding it turns a
fixed, dwindling set of animals into a renewable source. Breeding uses the
bridge's entity-id interaction so a moving target cannot turn a feed into an
air click. A narrow crosshair fallback remains only for clients that have not
received the newer bridge JAR yet.
"""

import logging
import time
from typing import Dict, List, Optional, Tuple

from .combat import entity_position, get_nearby_entities, hunt_mobs
from .inventory import count_item, select_item
from .navigation import goto

logger = logging.getLogger(__name__)

# Operator-identified distant herds, keyed by animal type. The local spawn
# biome has none of these animals within any practical search radius (a bug
# in the local search was ruled out live: get_entities/hunt_mobs work
# correctly elsewhere and even against animals summoned right next to a
# bot), so a known-good waypoint is the only way a base in this biome ever
# gets food or leather without this manual fallback.
KNOWN_HERD_WAYPOINTS: Dict[str, tuple] = {
    "cow": (-320, 72, -202),
}

# Breeding item per animal family (substring-matched against the entity type).
# Cows/sheep breed with wheat; pigs with carrots; chickens with seeds; rabbits
# with carrots. Kept small and explicit -- these are the passive food/leather
# animals worth farming.
BREEDING_FOOD: Dict[str, str] = {
    "mooshroom": "minecraft:wheat",
    "cow": "minecraft:wheat",
    "sheep": "minecraft:wheat",
    "pig": "minecraft:carrot",
    "chicken": "minecraft:wheat_seeds",
    "rabbit": "minecraft:carrot",
}


#: Passive animals that drop leather. Undead horse variants share the "horse"
#: substring but drop bones, so they must never be counted as a leather source.
LEATHER_SOURCE_ANIMALS = ("cow", "mooshroom", "horse", "donkey", "mule", "llama")
_NON_LIVESTOCK_MARKERS = ("skeleton", "zombie", "trader")


def survey_leather_sources(client, radius: int = 64) -> Dict[str, int]:
    """Count loaded leather-dropping animals by type, in one entity scan.

    A bounded hunt burns its whole timeout before reporting that a region has
    no animals in it. Surveying first turns that ten-minute discovery into a
    single query, which matters because an exhausted region stays exhausted:
    passive mobs only spawn during chunk generation, so a herd hunted to zero
    never comes back on its own.
    """
    counts: Dict[str, int] = {}
    for entity in get_nearby_entities(client, radius):
        etype = str(entity.get("type", "")).lower()
        if any(marker in etype for marker in _NON_LIVESTOCK_MARKERS):
            continue
        for animal in LEATHER_SOURCE_ANIMALS:
            if animal in etype:
                counts[animal] = counts.get(animal, 0) + 1
                break
    return counts


def breeding_food_for(animal_type: str) -> Optional[str]:
    at = animal_type.lower()
    for family, food in BREEDING_FOOD.items():
        if family in at:
            return food
    return None


def _animals_of_type(
    client, animal_type: str, radius: int, adults_only: bool
) -> List[dict]:
    """Passive animals of ``animal_type`` currently in range."""
    at = animal_type.lower()
    found = []
    for entity in get_nearby_entities(client, radius):
        etype = str(entity.get("type", "")).lower()
        if at not in etype:
            continue
        if adults_only and entity.get("is_baby", False):
            continue
        found.append(entity)
    return found


def count_herd(client, animal_type: str, radius: int = 16) -> int:
    """Total animals (adult + baby) of a type in range -- the herd-size signal
    used to confirm a breed actually produced offspring."""
    return len(_animals_of_type(client, animal_type, radius, adults_only=False))


def discover_herd(
    client,
    animal_type: str = "cow",
    *,
    radius: int = 64,
    timeout: float = 300.0,
    minimum_size: int = 2,
    max_distance: float = 384.0,
    stall_timeout: float = 30.0,
) -> Optional[tuple[int, int, int]]:
    """Explore until a renewable-size herd is observed, then verify it nearby.

    ``is_pathing`` is not a progress signal: Baritone can report it forever
    while repeatedly recalculating an unreachable route. Bound that state by
    observed displacement so callers can use a known waypoint instead of
    leaving a worker apparently paused for the full discovery timeout.
    """
    state = client.transport.dispatch("get_state", {})
    position = state.get("block_position", state.get("position", {}))
    origin_x = float(position.get("x", state.get("x", 0)) or 0)
    origin_z = float(position.get("z", state.get("z", 0)) or 0)
    deadline = time.monotonic() + max(1.0, float(timeout))
    exploring = False
    last_progress_at = time.monotonic()
    last_progress_x = origin_x
    last_progress_z = origin_z

    def stop() -> None:
        nonlocal exploring
        if exploring:
            client.transport.dispatch("cancel", {})
            client.transport.dispatch("chat", {"message": "#stop"})
            exploring = False

    try:
        while time.monotonic() < deadline:
            live = client.transport.dispatch("get_state", {})
            live_pos = live.get("block_position", live.get("position", {}))
            current_x = float(live_pos.get("x", live.get("x", origin_x)) or origin_x)
            current_z = float(live_pos.get("z", live.get("z", origin_z)) or origin_z)
            distance = ((current_x - origin_x) ** 2 + (current_z - origin_z) ** 2) ** 0.5
            if distance > float(max_distance):
                return None

            progress = (
                (current_x - last_progress_x) ** 2
                + (current_z - last_progress_z) ** 2
            ) ** 0.5
            if progress >= 2.0:
                last_progress_x = current_x
                last_progress_z = current_z
                last_progress_at = time.monotonic()
            elif exploring and time.monotonic() - last_progress_at >= max(
                3.0, float(stall_timeout)
            ):
                print(
                    "  Herd discovery made no displacement progress; "
                    "switching to the known renewable-source waypoint."
                )
                return None

            animals = _animals_of_type(client, animal_type, radius, adults_only=True)
            positioned = [entity_position(animal) for animal in animals]
            positioned = [value for value in positioned if value is not None]
            if len(positioned) >= int(minimum_size):
                stop()
                x = round(sum(value[0] for value in positioned) / len(positioned))
                y = round(sum(value[1] for value in positioned) / len(positioned))
                z = round(sum(value[2] for value in positioned) / len(positioned))
                if goto(
                    client,
                    x,
                    y,
                    z,
                    timeout=180,
                    check_interval=0.5,
                    tolerance=8.0,
                ) and count_herd(client, animal_type, radius=32) >= int(minimum_size):
                    return (x, y, z)
                return None

            if not exploring:
                client.transport.dispatch(
                    "explore",
                    {"x": int(origin_x), "z": int(origin_z)},
                )
                exploring = True
                last_progress_at = time.monotonic()
            time.sleep(3.0)
    finally:
        stop()
    return None


def feed_animal(client, animal: dict, food_item: str, max_distance: float = 6.0) -> bool:
    """Right-click ``food_item`` onto a specific animal by entity id.

    Returns True only when a food item was verifiably consumed, so a missed
    or rejected interaction reports failure instead of a false success.
    """
    entity_id = animal.get("id")
    position = animal.get("position") or {}
    if entity_id is None:
        return False
    if count_item(client, food_item) <= 0:
        return False
    if not select_item(client, food_item, allow_swap=True):
        return False

    before = count_item(client, food_item)
    try:
        result = client.transport.dispatch(
            "entity_interact",
            {"action": "feed", "entity_id": int(entity_id), "max_distance": float(max_distance)},
        )
        if not isinstance(result, dict) or not result.get("accepted", False):
            return False
    except Exception as exc:
        # Do not retry ambiguous timeouts: the first request might have fed the
        # animal. Fall back only when an old bridge explicitly rejects the new
        # command/action as unknown.
        message = str(exc).lower()
        unsupported = "unknown interaction action" in message or "unknown command" in message
        if not unsupported or not all(axis in position for axis in ("x", "y", "z")):
            return False
        try:
            client.transport.dispatch(
                "look_at",
                {
                    "x": float(position["x"]),
                    "y": float(position["y"]) + 0.5,
                    "z": float(position["z"]),
                },
            )
            time.sleep(0.2)
            client.transport.dispatch("use_item", {"duration_ms": 0})
        except Exception:
            return False

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        time.sleep(0.2)
        if count_item(client, food_item) < before:
            return True
    return count_item(client, food_item) < before


#: The server only accepts a right-click on an entity within about three
#: blocks. Live A1 2026-09-27..11-26: every breeding attempt (sheep, pigs,
#: cows) fed from where the bot stood, up to 16 m away, and none ever bred.
FEED_REACH = 3.0
#: Love mode lasts 30 s, and the parents have to walk to each other first.
CALF_WAIT = 30.0
#: Parents farther apart than this rarely find each other in time.
PAIR_SPREAD = 8.0


def _distance(a, b) -> float:
    return sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)) ** 0.5


def _closest_pair(adults: List[dict]) -> Optional[Tuple[dict, dict, float]]:
    placed = [(animal, entity_position(animal)) for animal in adults]
    placed = [(animal, pos) for animal, pos in placed if pos is not None and animal.get("id") is not None]
    best = None
    for i, (first, a) in enumerate(placed):
        for second, b in placed[i + 1:]:
            gap = _distance(a, b)
            if best is None or gap < best[2]:
                best = (first, second, gap)
    return best


def _approach_and_feed(client, animal: dict, food: str, radius: int) -> Tuple[bool, str]:
    """Walk within feeding reach of ``animal`` (it may wander) and feed it."""
    entity_id = animal.get("id")
    walks = 0
    for _attempt in range(4):
        current = next((e for e in get_nearby_entities(client, radius + 8) if e.get("id") == entity_id), None)
        if current is None:
            return False, "it wandered out of range"
        position = entity_position(current)
        if position is None:
            return False, "its position is unknown"
        if float(current.get("distance", FEED_REACH + 1)) > FEED_REACH - 0.5:
            if walks >= 2:
                return False, "could not get within reach of it"
            walks += 1
            goto(client, int(round(position[0])), int(round(position[1])), int(round(position[2])),
                 timeout=20, check_interval=0.25, tolerance=1.5)
            continue  # look again: it may have moved while we walked
        if feed_animal(client, current, food, max_distance=FEED_REACH):
            return True, ""
    return False, "the food was not taken (breeding cooldown or already in love)"


def breed_nearby(client, animal_type: str, radius: int = 8) -> Tuple[bool, str]:
    """Feed the two closest adults and wait for a calf; ``(bred, reason)``.

    Succeeds only when the herd is seen to grow, never on feeding alone.
    """
    food = breeding_food_for(animal_type)
    if food is None:
        return False, f"no breeding food known for {animal_type}"
    carried = count_item(client, food)
    if carried < 2:
        return False, f"carrying {carried} {food.split(':')[-1]}, need 2"
    adults = _animals_of_type(client, animal_type, radius, adults_only=True)
    if len(adults) < 2:
        return False, f"only {len(adults)} adult {animal_type} within {radius} m"
    pair = _closest_pair(adults)
    if pair is None:
        return False, f"no {animal_type} positions reported"
    first, second, gap = pair
    if gap > PAIR_SPREAD:
        return False, f"the closest two adult {animal_type} are {gap:.0f} m apart"

    herd_before = count_herd(client, animal_type, radius=max(radius, 16))
    for number, animal in enumerate((first, second), start=1):
        fed, why = _approach_and_feed(client, animal, food, radius)
        if not fed:
            return False, f"could not feed {animal_type} {number} of 2: {why}"

    deadline = time.monotonic() + CALF_WAIT
    while time.monotonic() < deadline:
        time.sleep(0.5)
        if count_herd(client, animal_type, radius=max(radius, 16)) > herd_before:
            return True, f"a {animal_type} calf was born"
    if count_herd(client, animal_type, radius=max(radius, 16)) > herd_before:
        return True, f"a {animal_type} calf was born"
    return False, f"both {animal_type} were fed but no calf appeared within {CALF_WAIT:.0f} s"


def breed_pair(client, animal_type: str, radius: int = 8) -> bool:
    """``breed_nearby`` for callers that only need whether a calf was born."""
    return breed_nearby(client, animal_type, radius)[0]


def breed_herd(
    client,
    location,
    animal_type: str = "cow",
    target_size: int = 6,
    max_pairs: int = 4,
) -> bool:
    """Travel to a known herd and breed it up toward ``target_size``.

    ``location`` is an (x, y, z) waypoint (e.g. the operator-provided cow
    coordinate). Best-effort: breeds as many pairs as wheat/animals allow,
    stopping at target_size, max_pairs, or when a breed fails (out of food,
    too few adults, animals wandered). Returns True if the herd grew at all.
    """
    if not isinstance(location, (list, tuple)) or len(location) != 3:
        return False
    lx, ly, lz = (int(v) for v in location)

    if not goto(client, lx, ly, lz, timeout=600, check_interval=0.5, tolerance=3.0):
        logger.warning("Could not reach herd at %s", (lx, ly, lz))
        return False

    start = count_herd(client, animal_type, radius=16)
    grown = start
    for _ in range(max_pairs):
        if grown >= target_size:
            break
        if not breed_pair(client, animal_type):
            break
        grown = count_herd(client, animal_type, radius=16)

    if grown > start:
        print(f"  Herd of {animal_type} grew {start} -> {grown} at {(lx, ly, lz)}.")
        return True
    print(f"  Herd of {animal_type} did not grow (had {start}) at {(lx, ly, lz)}.")
    return False


def visit_known_herd_for_loot(
    client,
    required_loot: Dict[str, int],
    animal_type: str = "cow",
    *,
    preserve_breeding_pair: bool = False,
    location=None,
) -> bool:
    """Travel to a known distant herd and hunt it for food/leather.

    Last-resort fallback for a base in an animal-sparse biome: the local
    bounded search (hunt_mobs/acquire_emergency_food) can retry forever in
    place and never succeed there, so this explicitly leaves for a
    known-good location instead. Breeds the herd first when wheat is
    carried, so a renewable herd -- not a one-shot kill -- is what actually
    gets hunted. ``required_loot`` here means absolute carried amounts (not a
    gain-since-call baseline like hunt_mobs uses internally): this function
    can be called with the target already satisfied, and a baseline captured
    at call time would always read zero gain, wrongly reporting "still
    missing" for loot already banked.
    """
    location = location or KNOWN_HERD_WAYPOINTS.get(animal_type)
    if location is None:
        logger.warning("No known herd waypoint for %s", animal_type)
        return False
    lx, ly, lz = location

    def deficits() -> Dict[str, int]:
        return {
            item: target - count_item(client, item)
            for item, target in required_loot.items()
            if count_item(client, item) < target
        }

    if not deficits() and not preserve_breeding_pair:
        return True

    if not goto(client, lx, ly, lz, timeout=900, check_interval=0.5, tolerance=6.0):
        logger.warning("Could not reach known herd at %s", location)
        return False

    # Best-effort: breeding failure (out of wheat, too few adults) should not
    # block the hunt that's the actual point of this trip.
    breed_pair(client, animal_type)

    missing = deficits()
    max_kills = None
    if preserve_breeding_pair:
        herd_size = count_herd(client, animal_type, radius=32)
        max_kills = max(0, herd_size - 2)
        if missing and max_kills == 0:
            logger.warning(
                "Known herd at %s has no safely huntable animals beyond its pair",
                location,
            )
            return False
    if missing:
        result = hunt_mobs(
            client,
            mob_types=[animal_type],
            required_loot=missing,
            search_radius=32,
            timeout=300,
            heal_threshold=10.0,
            max_distance_from_origin=48.0,
            max_kills=max_kills,
        )
        if not result or not result.success:
            return False

    if not preserve_breeding_pair:
        return True

    # Hunting can pull the player away from the waypoint. Return before
    # counting so a remote or unloaded survivor is not mistaken for a
    # renewable source. Two nearby adults are the minimum future breeding
    # population; anything less is a one-shot food cache.
    if not goto(client, lx, ly, lz, timeout=300, check_interval=0.5, tolerance=8.0):
        return False
    remaining = count_herd(client, animal_type, radius=32)
    if remaining < 2:
        logger.warning(
            "Known herd at %s is not renewable: only %s %s remain",
            location,
            remaining,
            animal_type,
        )
        return False
    return True
