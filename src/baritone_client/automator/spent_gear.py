"""Bank retired tools by wear and store spare tools and iron armour under pack pressure.

Spent tools ride along forever. ``equip_best_pickaxe`` takes the most durable
pickaxe and the tunnel miner refuses one at or under
``PICKAXE_RETURN_RESERVE``. Combat prefers a weapon above
``WORN_OUT_USES``, and a bow is no weapon without arrows. So the worn stack is
never used up and never put away: the bank lists name no tools, and a by-id
deposit could not tell the spent twin from the good one anyway.

Live A1 2026-12-07: three bows at 3-16 uses with no arrows, a stone pickaxe at
19 uses beside a new one, and a stone sword at 16 uses beside an iron sword
held 5 of the 27 used slots. Iron trips need 10 free slots and had 9, and
every bank list moved 0 stacks.

Retired armour piles up the same way. Armour upkeep crafts a replacement once
a worn piece falls to the combat floor, and the old piece lands in the pack.
Live A1 2026-12-09: ten iron pieces at 39-62 uses, beside a worn set at
103-191, held 10 of 29 used slots. Every iron trip was refused for space
while seven home chests had about 44 free slots.

Prefer storage with recorded room, then check unscanned or stale destinations
within the same visit budget. Only the open screen can establish space.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, List, Set, Tuple

from ..common.storage_machines import general_rows
from .goal_reservations import protected_gear_slots

ARROWS = frozenset({"minecraft:arrow", "minecraft:spectral_arrow", "minecraft:tipped_arrow"})
#: Armour retired by wear. Leather boots stop freezing and gold is the piglin
#: ward, so a carried leather or golden piece is never retired, however worn.
RETIRED_ARMOR = frozenset({"copper", "chainmail", "iron", "diamond", "netherite"})
#: No combat, trade or craft code uses a crossbow, in any condition. Pillagers
#: drop them, and no rule named them: live A1 2026-12-31 two held 2 of 27 used
#: slots, and 97 tidies in 18 hours ended "no_excess" one slot short.
#: The dropped ones are not ``plain_for_repair``, so never ask for that here.
CROSSBOW = "minecraft:crossbow"
#: Home bounds, the same as the spoil purge and the prep's storage gate.
HOME_RADIUS = 32.0
HOME_VERTICAL = 8.0
#: Chests visited per call; a stale catalog row costs one wasted visit.
MAX_HOME_CHESTS = 3


def spent_gear(entries: Iterable[dict], worn: Iterable[dict] = ()) -> Set[Tuple[str, int]]:
    """``(id, damage)`` of carried tool stacks that nothing will use again.

    A pickaxe at or under the return reserve is spent only beside a durable
    stone-or-better pickaxe, and a sword at or under ``WORN_OUT_USES`` only
    beside a weapon above it. A bow at or under ``WORN_OUT_USES`` is spent
    when no arrows are carried or a better bow is. A crossbow is always spent,
    because nothing here shoots one. A carried armour piece at
    or under the combat floor is spent only while ``worn`` (the bridge's
    ``armor`` list) has a piece for that slot of at least its tier above the
    floor. Unknown wear never counts.
    """
    from ..common.combat_loadout import remaining_durability
    from ..common.inventory import MIN_COMBAT_ARMOR_DURABILITY, _armor_identity
    from ..common.tunnel_miner import MINING_PICKAXES, PICKAXE_RETURN_RESERVE
    from .weapon_upkeep import WORN_OUT_USES

    carried = [e for e in entries if isinstance(e, dict) and int(e.get("count", 0) or 0) > 0]
    tools = [(e, remaining_durability(e)) for e in carried if type(e.get("damage")) is int]
    tools = [(str(e.get("id", "")), e["damage"], uses) for e, uses in tools if uses is not None]

    def replaced(kind, floor: int) -> bool:
        return any(kind(item_id) and uses > floor for item_id, _damage, uses in tools)

    arrows = any(e.get("id") in ARROWS for e in carried)
    rules = (
        (lambda i: i.endswith("_pickaxe"), PICKAXE_RETURN_RESERVE,
         replaced(MINING_PICKAXES.__contains__, PICKAXE_RETURN_RESERVE)),
        (lambda i: i.endswith("_sword"), WORN_OUT_USES,
         replaced(lambda i: i.endswith(("_sword", "_axe")), WORN_OUT_USES)),
        (lambda i: i == "minecraft:bow", WORN_OUT_USES,
         not arrows or replaced(lambda i: i == "minecraft:bow", WORN_OUT_USES)),
        (lambda i: i == CROSSBOW, math.inf, True),
    )
    spent = {
        (item_id, damage)
        for item_id, damage, uses in tools
        for kind, floor, gone in rules
        if kind(item_id) and gone and uses <= floor
    }
    covered: dict = {}  # armour slot -> best tier worn above the floor
    for item in worn or ():
        identity = _armor_identity(str(item.get("id", ""))) if isinstance(item, dict) else None
        if identity and type(item.get("count")) is int and item["count"] > 0 and type(item.get("damage")) is int:
            uses = remaining_durability(item)
            if uses is not None and uses > MIN_COMBAT_ARMOR_DURABILITY:
                covered[identity[1]] = max(covered.get(identity[1], 0), identity[2])
    for item_id, damage, uses in tools:
        identity = _armor_identity(item_id)
        if (identity and identity[0] in RETIRED_ARMOR and uses <= MIN_COMBAT_ARMOR_DURABILITY
                and covered.get(identity[1], 0) >= identity[2]):
            spent.add((item_id, damage))
    return spent


def _pressed(entries):
    """Whether the pack holds more stacks than an iron trip leaves room for."""
    from .iron_stockpile import ROOM_WANTED

    return sum(type(e.get("count")) is int and e["count"] > 0 for e in entries) > 36 - ROOM_WANTED


def _surplus_armor(entries):
    """Bank plain iron duplicates under pressure, keeping the best usable spare.

    This is storage only. Never classify usable spares as recycling inputs.
    """
    from ..common.inventory import MIN_COMBAT_ARMOR_DURABILITY

    if not _pressed(entries):
        return set()
    surplus = set()
    for piece in ("helmet", "chestplate", "leggings", "boots"):
        item = "minecraft:iron_" + piece
        group = [e for e in entries if e.get("id") == item and e.get("count")]
        if len(group) < 2 or not all(
                e.get("plain_for_repair") is True and e["count"] == 1
                and type(e.get("damage")) is int and type(e.get("max_damage")) is int
                and 0 <= e["damage"] < e["max_damage"] == group[0]["max_damage"] for e in group):
            continue
        best = min(e["damage"] for e in group)
        if group[0]["max_damage"] - best > MIN_COMBAT_ARMOR_DURABILITY:
            surplus.update((item, e["damage"]) for e in group if e["damage"] > best)
    return surplus


_STONE_PICK = "minecraft:stone_pickaxe"


def _spare_picks(entries, state=None):
    """Return depositable slots in this view only, leaving the best stone backup.

    Inventory and container screens number the hotbar differently. Never carry
    a slot number between views or use wear alone to identify an identical twin.
    """
    from ..common.tunnel_miner import PICKAXE_RETURN_RESERVE

    if not _pressed(entries):
        return set()

    def usable(e, item, maximum):
        damage = e.get("damage")
        return (e["id"] == item and e["count"] == 1 and type(damage) is int
                and e.get("max_damage") == maximum and 0 <= damage < maximum - PICKAXE_RETURN_RESERVE)

    # Without iron, keep both a working stone pick and a return spare.
    keep = 1 if any(usable(e, "minecraft:iron_pickaxe", 250) for e in entries) else 2
    if keep == 2 and getattr(state, "custom_data", {}).get("pearl_gear_resupply") is not True:
        return set()
    picks = sorted((e["damage"], e["slot"]) for e in entries
                   if usable(e, _STONE_PICK, 131) and e.get("plain_for_repair") is True)
    return {slot for _, slot in picks[keep:]}


_STONE_SWORD = "minecraft:stone_sword"
_SHIELD = "minecraft:shield"
_GOOD_SWORDS = ("minecraft:iron_sword", "minecraft:diamond_sword", "minecraft:netherite_sword")


def _uses(e):
    damage, maximum = e.get("damage"), e.get("max_damage")
    if e.get("count") != 1 or type(damage) is not int or type(maximum) is not int or not 0 <= damage < maximum:
        return None
    return maximum - damage


def _spare_swords(entries):
    """Under pack pressure, slots of plain stone swords beyond the best one, beside a sound better sword.

    Live A1 2026-12-17: two stone swords at 57 and 75 uses rode beside an
    iron sword at 215, while the iron trip lacked one free slot.
    """
    from .weapon_upkeep import WORN_OUT_USES

    if not _pressed(entries) or not any(
            e.get("id") in _GOOD_SWORDS and (_uses(e) or 0) > WORN_OUT_USES for e in entries):
        return set()
    swords = sorted((e["damage"], e["slot"]) for e in entries if e.get("id") == _STONE_SWORD
                    and (_uses(e) or 0) > WORN_OUT_USES and e.get("plain_for_repair") is True)
    return {slot for _, slot in swords[1:]}


def _spare_shields(entries, worn=()):
    """Under pack pressure, slots of plain carried shields too worn to take on an expedition.

    Only while another shield, carried or in the offhand, has twice the
    expedition floor: one barely over it would leave no fallback when it
    breaks. Live A1 2026-12-17: a spare at 22 uses rode beside a 175-use
    offhand shield, while the iron trip lacked one free slot.
    """
    from ..common.combat_loadout import EXPEDITION_SHIELD_MIN_USES as ENOUGH

    shields = [e for e in (*entries, *worn) if isinstance(e, dict) and e.get("id") == _SHIELD]
    if not _pressed(entries) or not any((_uses(e) or 0) >= 2 * ENOUGH for e in shields):
        return set()
    return {e["slot"] for e in entries if e.get("id") == _SHIELD and e.get("plain_for_repair") is True
            and _uses(e) is not None and _uses(e) < ENOUGH}


_COPPER_SLOTS = {f"minecraft:copper_{piece}": slot for slot, piece in
                 enumerate(("boots", "leggings", "chestplate", "helmet"), 36)}


def _replaced_copper(entries, worn):
    """Store plain interim gear only under pressure and with durable protection on."""
    from ..common.inventory import MIN_COMBAT_ARMOR_DURABILITY

    if not _pressed(entries):
        return set()
    result = set()
    for stack in entries:
        item = stack.get("id")
        if (item not in _COPPER_SLOTS or stack.get("plain_for_repair") is not True
                or (_uses(stack) or 0) <= MIN_COMBAT_ARMOR_DURABILITY):
            continue
        matching = [e for e in worn if isinstance(e, dict) and e.get("slot") == _COPPER_SLOTS[item]]
        if len(matching) != 1:
            continue
        equipped = matching[0]
        if (equipped.get("id") in {item.replace("copper_", tier + "_") for tier in ("iron", "diamond", "netherite")}
                and (_uses(equipped) or 0) > MIN_COMBAT_ARMOR_DURABILITY):
            result.add(stack["slot"])
    return result


def _spare_gear(entries, worn=(), state=None):
    """Reassess plain backup bows on each click, keeping the healthiest bow."""
    from .weapon_upkeep import WORN_OUT_USES

    bows = set()
    if _pressed(entries):
        candidates = sorted((e["damage"], e["slot"]) for e in entries
                            if e.get("id") == "minecraft:bow" and e.get("plain_for_repair") is True
                            and e.get("max_damage") == 384 and (_uses(e) or 0) > WORN_OUT_USES)
        bows.update(slot for _, slot in candidates[1:])
    return (bows | _spare_picks(entries, state) | _spare_swords(entries) | _spare_shields(entries, worn)
            | _replaced_copper(entries, worn))


def _retired_pick(source, player, worn=()):
    # Older bridges omit the plain flag. Keep their existing wear-only rule
    # for retired picks, but never apply that fallback to usable spares.
    return (source.get("plain_for_repair", True) is True
            and (_STONE_PICK, source["damage"]) in spent_gear(player))


def _bank_protection(state, player, worn):
    """Re-evaluate the working substitute and customized gear on each screen."""
    return protected_gear_slots(state, player, worn) | {
        stack["slot"] for stack in player if stack.get("plain_for_repair") is False
        and str(stack.get("id")).endswith(("_pickaxe", "_sword"))
    }


def _still_retired(source, player, worn=()):
    return (source["id"], source["damage"]) in spent_gear(player)


def _still_surplus(source, player, worn=()):
    if source["id"] in _COPPER_SLOTS:
        return source["slot"] in _replaced_copper(player, worn)
    if source["id"] in (_STONE_PICK, _STONE_SWORD, _SHIELD, "minecraft:bow"):
        return source["slot"] in _spare_gear(player, worn)
    return (source["id"], source["damage"]) in _surplus_armor(player)


def _carried_spent(client: Any, state: Any) -> Tuple[list, Set[Tuple[str, int]]]:
    """``(worn, spent)`` from one fresh inventory read; nothing is spent when unread.

    ``worn`` is the armour plus the offhand, so a shield held there covers a
    worn spare in the pack.
    """
    from ..inventory_evidence import _carried_slots, unwrap_inventory, valid_inventory

    raw = client.transport.dispatch("get_inventory", {})
    data = unwrap_inventory(raw)
    if not valid_inventory(raw) or not isinstance(data, dict) or not isinstance(data.get("inventory"), list):
        return [], set()
    carried = [e for e in data["inventory"] if isinstance(e, dict)
               and type(e.get("slot")) is int and 0 <= e["slot"] < 36]
    worn = [e for key in ("armor", "offhand") if isinstance(data.get(key), list)
            for e in data[key] if isinstance(e, dict)]
    spare = _spare_gear(_carried_slots(raw) or [], worn, state) if data.get("snapshot_valid") is True else set()
    picks = {(e["id"], e["damage"]) for e in carried if e["slot"] in spare}
    candidates = spent_gear(carried, worn) | _surplus_armor(carried) | picks
    protected = _bank_protection(state, carried, worn)
    available = {(e["id"], e["damage"]) for e in carried if e["slot"] not in protected
                 and isinstance(e.get("id"), str) and type(e.get("damage")) is int}
    return worn, candidates & available


def _home_rows(catalog, anchor):
    for row in general_rows(catalog):
        try:
            position = (int(row["x"]), int(row["y"]), int(row["z"]))
            capacity, used = row.get("capacity_slots"), row.get("occupied_slots")
            room = None if capacity is None or used is None else int(capacity) - int(used)
        except (KeyError, TypeError, ValueError):
            continue
        kind = str(row.get("container_type", ""))
        if (row.get("dimension") not in ("minecraft:overworld", "overworld")
                or kind not in ("minecraft:chest", "minecraft:barrel", "minecraft:trapped_chest")
                or row.get("status") in ("missing", "legacy_empty")
                or math.hypot(position[0] - anchor[0], position[2] - anchor[2]) > HOME_RADIUS
                or abs(position[1] - anchor[1]) > HOME_VERTICAL):
            continue
        yield position, row, room


def home_chests_with_room(catalog: Any, anchor) -> List[Tuple[int, int, int]]:
    """Home chests the catalog last saw with a free slot: roomiest, then nearest, first."""
    found = [(-room, math.dist(pos, anchor), pos)
             for pos, _, room in _home_rows(catalog, anchor) if room is not None and room > 0]
    return [position for _, _, position in sorted(found)]


def reserved_home_cells(catalog, items=(), *, include_machines=True):
    """Protect allocated chests and potential joined halves from generic access.

    A neighboring chest may be the same inventory. Without live pair evidence
    keep that position clear too, including when choosing an expansion spot.
    """
    from ..common.storage_organizer import _container_category, _metadata, category_for_item

    reserved = set(getattr(catalog, "machine_cells", ())) if include_machines else set()
    for row in catalog.list_containers():
        if row.get("dimension") not in ("minecraft:overworld", "overworld"):
            continue
        category = _container_category(row)
        if (_metadata(row).get("player_owned") is not True
                and (not category or (items and all(category_for_item(i) == category for i in items)))):
            continue
        x, y, z = (int(row[key]) for key in "xyz")
        reserved.add((x, y, z))
        if row.get("container_type") != "minecraft:barrel":
            reserved.update(((x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1)))
    return reserved


def home_deposit_targets(client, catalog, anchor, items):
    """Rank eligible destinations. Never offer unrelated items to a reserved chest."""
    from ..common.chest_pairs import chest_partner
    from ..observability import emit_diagnostic
    from ..common.storage_organizer import _container_category, _metadata, category_for_item

    allowed = {}
    contents = {}
    if hasattr(catalog, "find_item"):
        for item in items:
            for row in catalog.find_item(item):
                if row.get("dimension") in ("minecraft:overworld", "overworld"):
                    contents.setdefault((row["x"], row["y"], row["z"]), set()).add(item)
    ranked = []
    skipped = {"player_owned": 0, "category": 0, "paired": 0, "incompatible_pair": 0}
    evidence = {}
    for pos, row, room in _home_rows(catalog, anchor):
        category = _container_category(row)
        permitted = {item for item in items if not category or category_for_item(item) == category}
        if _metadata(row).get("player_owned") is True:
            permitted.clear()
            skipped["player_owned"] += 1
        elif not permitted:
            skipped["category"] += 1
        allowed[pos] = permitted
        if not permitted:
            continue
        # A full chest can take a partial stack, or its last scan can be stale.
        # Probe unscanned landmarks before revisiting the oldest full snapshots.
        tier = 1 if room is None else 0 if room > 0 else 2
        rank = float(row.get("last_inventory_scan") or 0) if tier == 2 else -(room or 0)
        matching = tier == 0 and bool(permitted.intersection(contents.get(pos, ())))
        evidence[pos] = {"position": pos, "catalog_free": room,
                         "category": category, "matching_stock": matching}
        ranked.append((tier, not category, not matching, rank, math.dist(pos, anchor), pos))

    targets = []
    seen = set()
    for *_, pos in sorted(ranked)[:2 * MAX_HOME_CHESTS]:
        if pos in seen:
            skipped["paired"] += 1
            continue
        partner = chest_partner(client, pos)
        seen.update((pos, partner))
        permitted = allowed[pos] & allowed.get(partner, allowed[pos])
        if permitted:
            targets.append((pos, permitted))
        else:
            skipped["incompatible_pair"] += 1
        if len(targets) >= MAX_HOME_CHESTS:
            break
    emit_diagnostic("storage_plan", direction="deposit", candidates=len(ranked),
               skipped=skipped, ranked_targets=[evidence[pos] for pos, _ in targets])
    return targets


def bank_spent_gear_at_home(client: Any, state: Any, anchor) -> int:
    """Bank spent gear in home chests with room; return the stacks moved.

    The catalog only picks where to look: each chest is opened and every
    move is verified, so a stale row costs one visit and moves nothing.
    """
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..core.exceptions import CommandError

    if anchor is None:
        return 0
    items = {item for item, _ in _carried_spent(client, state)[1]}
    if not items:
        return 0  # the common case: no catalog read, no chest opened
    try:
        from ..common.storage_catalog import catalog_for

        chests = home_deposit_targets(client, catalog_for(client, state), anchor, items)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:  # the catalog is a hint; prep goes on without it
        print(f"IRON PREPARATION: spent-gear chest lookup deferred ({exc})")
        return 0
    moved = 0
    for chest, allowed in chests:
        if allowed != items:
            continue  # bank_spent_gear acts on every spent stack in the open screen
        try:
            moved += bank_spent_gear(client, chest, state=state)
        except CommandError as exc:
            print(f"IRON PREPARATION: spent-gear interaction rejected at {chest} ({exc})")
        if not _carried_spent(client, state)[1]:
            break
    return moved


def bank_spent_gear(client: Any, chest, *, state: Any = None) -> int:
    """Quick-move retired or surplus stacks into one verified chest."""
    from collections import Counter

    from ..common import harness_ops
    from ..common.chest_pairs import complete_screen
    from ..common.container_reads import open_verified_container
    from ..common.container_transfer import verified_quick_move
    from ..common.storage_catalog import catalog_for, observe_open_container
    from ..common.storage_diagnostics import report_transfer
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    worn, spent = _carried_spent(client, state)
    if not spent:
        return 0  # nothing spent, or no evidence: never open a chest for it
    position = tuple(int(axis) for axis in chest)
    try:
        from ..common.warehouse_recovery import separate_overflow
        catalog = catalog_for(client, state)
        if position in getattr(catalog, "machine_cells", ()):
            return 0
        reserved = reserved_home_cells(catalog, {item for item, _ in spent})
        if position in reserved and not separate_overflow(client, catalog, state, position):
            return 0
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"IRON PREPARATION: gear storage assignment unavailable ({exc})")
        return 0
    moved = 0
    opened = open_verified_container(client, position, attempts=1, allow_recovery_access=False)
    if opened is None:
        return 0
    try:
        try:
            data = complete_screen(opened)
        except ValueError:
            return 0
        sync_id = data.get("sync_id", opened.get("sync_id"))
        if type(sync_id) is not int or sync_id <= 0:
            return 0
        chest_slots = len(data["slots"]) - 36
        if position in reserved:
            try:
                if chest_slots != 27 or not separate_overflow(client, catalog, state, position):
                    return 0
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
            except Exception as exc:
                print(f"IRON PREPARATION: gear chest separation unverified ({exc})")
                return 0
        player = [s for s in data["slots"] if s["slot"] >= chest_slots]
        # Judge wear from the open screen itself: these are the stacks clicked.
        # A chest screen shows no armour slots, so the worn set comes from the
        # inventory read; opening a chest does not change what is worn.
        retired = spent_gear(player, worn)
        spare = _spare_gear(player, worn, state)
        picks = {(s["id"], s["damage"]) for s in player if s["slot"] in spare}
        wanted = (retired | _surplus_armor(player) | picks) & spent
        protected = _bank_protection(state, player, worn)
        expected = Counter()
        # Bank retired equipment first, then the most worn usable spares.
        for stack in sorted(player, key=lambda s: (1, -s["damage"]) if s["slot"] in spare else (0, 0)):
            count = stack.get("count")
            if (stack["slot"] in protected or count != 1 or type(stack.get("damage")) is not int
                    or (stack["id"], stack["damage"]) not in wanted):
                continue
            if stack["id"] == _STONE_PICK and stack.get("plain_for_repair", True) is not True:
                continue
            if (stack["id"], stack["damage"]) in picks and stack["slot"] not in spare:
                continue  # protected backup or custom twin with identical wear
            guard = _still_surplus
            if (stack["id"], stack["damage"]) in retired:
                if stack["id"] == _STONE_PICK:
                    guard = _retired_pick
                elif stack["id"].endswith(("_pickaxe", "_sword")):
                    guard = _still_retired
                else:
                    guard = None

            def still_bankable(source, current):
                if source["id"] == _STONE_PICK and guard is _still_surplus:
                    return (source["slot"] not in _bank_protection(state, current, worn)
                            and source["slot"] in _spare_picks(current, state))
                if source["id"] in _COPPER_SLOTS and guard is _still_surplus:
                    # The chest screen omits armor. Confirm the upgrade is
                    # still equipped before releasing its working substitute.
                    fresh, eligible = _carried_spent(client, state)
                    if ((source["id"], source["damage"]) not in eligible
                            or not _still_surplus(source, current, fresh)):
                        return False
                return (source["slot"] not in _bank_protection(state, current, worn)
                        and (guard is None or guard(source, current, worn)))

            if verified_quick_move(client, slot=stack["slot"], item_id=stack["id"], before_count=count,
                                   sync_id=sync_id, expected_damage=stack["damage"],
                                   source_guard=still_bankable) != count:
                break
            moved += 1
            expected[stack["id"], stack["damage"]] += 1

        def gear_counts(screen, stored):
            return Counter((s["id"], s["damage"]) for s in screen["slots"]
                           if (s["slot"] < chest_slots) == stored and s["count"] == 1
                           and type(s.get("damage")) is int and (s["id"], s["damage"]) in wanted)

        # Record the chest even when it took nothing: a full chest whose
        # catalog row still shows room would be revisited on every prep.
        labels = {"label": "home_storage", "purpose": "general_storage"} if moved else {}
        try:
            final = client.transport.dispatch("get_screen", {})
            report_transfer("deposit", position, opened, final, moved)
            current = complete_screen(final, chest_slots)
            final_sync = current.get("sync_id", final.get("sync_id"))
            if type(final_sync) is not int or final_sync != sync_id:
                return 0
            if (gear_counts(current, True) != gear_counts(data, True) + expected
                    or gear_counts(data, False) != gear_counts(current, False) + expected):
                return 0
        except ValueError:
            return 0
        try:
            observe_open_container(client, position, final, state=state, **labels)
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            print(f"IRON PREPARATION: spent-gear catalog update deferred ({exc})")
    finally:
        harness_ops.close_container(client)
    if moved:
        print(f"IRON PREPARATION: banked {moved} spent or spare gear stack(s) at {position}")
    return moved


__all__ = [
    "ARROWS", "HOME_RADIUS", "HOME_VERTICAL", "MAX_HOME_CHESTS", "RETIRED_ARMOR",
    "bank_spent_gear", "bank_spent_gear_at_home", "home_chests_with_room", "home_deposit_targets", "spent_gear",
]
