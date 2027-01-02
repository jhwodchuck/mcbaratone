"""Recover plain iron armor for a pearl hunt before asking for fresh iron."""

from math import dist
import sqlite3

from ..common import inventory, pearl_recovery
from ..common.armor_swap import swap_armor_in
from ..common.food_supply import _base_anchor
from ..common.path_lighting import INTERRUPTS
from ..common.storage_access import unavailable
from ..common.storage_organizer import _fleet_managed, _metadata
from ..common.tasks import PacingHoldRequired
from ..observability import emit_diagnostic
from . import gear_recycling as gear
from .station_supplies import _Stock

MINIMUM = inventory.MIN_COMBAT_ARMOR_DURABILITY
#: A walk home this short is safer after dark than standing outside until dawn.
NIGHT_WALK = 48


def needs_resupply(state):
    return getattr(state, "custom_data", {}).get("pearl_gear_resupply") is True


def _candidates(state, anchor, item):
    catalog = _Stock(state)
    excluded = gear.reserved_home_cells(catalog, [item]) | unavailable(state)
    allowed = set()
    for pos, row, _ in gear._home_rows(catalog, anchor):
        if (pos in excluded or row.get("container_type") != "minecraft:chest"
                or row.get("capacity_slots") not in (27, 54)):
            continue
        metadata = _metadata(row)
        if metadata.get("player_owned") or (metadata.get("canonical_coordinate")
                and tuple(metadata["canonical_coordinate"]) != pos):
            continue
        if _fleet_managed(row) or row.get("purpose") == "mining_overflow":
            allowed.add(pos)

    def sources(**kwargs):
        return {tuple(row[a] for a in "xyz"): row["count"] for row in catalog.find_item(item, **kwargs)
                if row.get("dimension") == gear.OVERWORLD}

    fresh = sources(max_damage_taken=gear.DURABILITY[item] - MINIMUM)
    promising = sources(max_damage_taken=gear.DURABILITY[item] - MINIMUM // 2)
    stock = sources()
    # A boxed-in stack and a single worn spare must not hide a third
    # accessible chest with the matching repair input.
    return sorted(allowed.intersection(stock), key=lambda pos: (
        pos not in fresh, pos not in promising, -stock[pos], dist(pos, anchor)))[:3]


def _uses(stack):
    return stack["max_damage"] - stack["damage"]


def _choose(stacks, item):
    """A single durable piece wins. Otherwise require a useful vanilla repair."""
    plain = sorted((s for s in stacks if s["id"] == item and gear._plain(s)), key=_uses, reverse=True)
    if plain and _uses(plain[0]) >= MINIMUM:
        return plain[:1]
    if len(plain) >= 2 and sum(map(_uses, plain[:2])) + gear.DURABILITY[item] // 20 >= MINIMUM:
        return plain[:2]
    return []


def _fetch(client, state, anchor, pos, item, *, observed=None, partner=None):
    """Recheck every candidate under its current menu before withdrawing."""
    raw = gear.open_verified_container(client, pos, attempts=1, allow_recovery_access=False)
    if raw is None:
        if getattr(client, "_storage_survival_abort", False):
            raise PacingHoldRequired("pearl armor storage approach unsafe")
        emit_diagnostic("pearl_armor", item=item, reason="chest_unavailable", chest=pos)
        return False
    try:
        data = gear.complete_screen(raw)
        sync = data.get("sync_id")
        size = len(data["slots"]) - 36
        gear._require(type(sync) is int and sync > 0 and data.get("cursor_empty") is True, "invalid_chest")
        stored = [s for s in data["slots"] if s["slot"] < size]
        carried = [s for s in data["slots"] if s["slot"] >= size]
        chosen = _choose(stored, item)
        if not chosen:
            plain = [s for s in stored if s["id"] == item and gear._plain(s)]
            other = [s for s in carried if s["id"] == item and gear._plain(s)]
            if partner:
                other.append(partner)
            if plain:
                best = max(plain, key=_uses)
                if other and len(_choose([best, max(other, key=_uses)], item)) == 2:
                    chosen = [best]
                elif observed is not None:
                    observed.append((pos, best))
        if not chosen or sum(not s["count"] for s in carried) <= len(chosen):
            emit_diagnostic("pearl_armor", item=item, chest=pos,
                            reason="no_plain_durable_spare_or_pair" if not chosen else "pack_full")
            gear.observe_open_container(client, pos, data, state=state)
            return False
        for source in chosen:
            gear._safe(client, anchor)
            gear._require(gear.verified_quick_move(
                client, slot=source["slot"], item_id=item, before_count=1, sync_id=sync,
                expected_damage=source["damage"],
                source_guard=lambda current, pack, expected=source: current == expected,
            ) == 1, "withdrawal_unverified")
        final = gear.complete_screen(client.transport.dispatch("get_screen", {}), size)
        gear._require(final.get("sync_id") == sync and final.get("cursor_empty") is True, "menu_changed")
        pack = [s for s in final["slots"] if s["slot"] >= size]
        left = [s for s in final["slots"] if s["slot"] < size]
        gear._require(gear._contents(pack) == gear._contents(carried) + gear._contents(chosen)
                      and gear._contents(left) + gear._contents(chosen) == gear._contents(stored),
                      "transfer_delta")
        gear.observe_open_container(client, pos, final, state=state)
        return True
    finally:
        client.transport.dispatch("close_screen", {})


def _cover(slots, selected, piece):
    """Only a verified durable plain substitute can free the worn iron piece."""
    return next((s for s in slots[9:45] if s["slot"] != selected
                 and s["id"] == "minecraft:copper_" + piece and s["count"] == 1
                 and s.get("plain_for_repair") is True
                 and type(s.get("max_damage")) is int and type(s.get("damage")) is int
                 and 0 <= s["damage"] <= s["max_damage"] - MINIMUM), None)


def _inputs(slots, selected, piece, item, prior):
    pack = [s for s in slots[9:45] if s["slot"] != selected]
    direct = _choose(pack, item)
    if direct or prior["id"] != item or not gear._plain(prior):
        return direct, None
    cover = _cover(slots, selected, piece)
    return (_choose(pack + [prior], item), cover) if cover else ([], None)


def _stage_worn(client, slots, selected, index, piece, prior, cover, item):
    """Swap directly into protection before moving the old armor to the grid."""
    source = cover["slot"]
    expected = slots.copy()
    expected[index], expected[source] = dict(cover, slot=index), dict(prior, slot=source)
    pair, _ = _inputs(expected, selected, piece, item, expected[index])
    gear._require(len(pair) == 2, "partner_changed")
    for grid, stack in enumerate(pair, 1):
        gear._staging_plan(expected, selected, stack, grid)
    gear._require(gear._read_pack(client) == (slots, selected), "menu_changed")
    swap_armor_in(client, piece, dict(cover, slot=source - 36 if source >= 36 else source))
    gear._require(gear._read_pack(client) == (expected, selected), "cover_swap_unverified")
    return expected, pair


def _replace(client, state, anchor, piece, item, prior):
    slots, selected = gear._read_pack(client)
    candidates, cover = _inputs(slots, selected, piece, item, prior)
    if not candidates:
        observed = []
        for pos in _candidates(state, anchor, item):
            gear._safe(client, anchor)
            observed.sort(key=lambda pair: _uses(pair[1]), reverse=True)
            partner = observed[0][1] if observed else None
            if cover and (not partner or _uses(prior) > _uses(partner)):
                partner = prior
            if _fetch(client, state, anchor, pos, item, observed=observed, partner=partner):
                slots, selected = gear._read_pack(client)
                if observed and not _inputs(slots, selected, piece, item, prior)[0]:
                    gear._safe(client, anchor)
                    if not _fetch(client, state, anchor, observed[0][0], item):
                        return False
                break
        else:
            emit_diagnostic("pearl_armor", item=item, reason="no_eligible_source")
            return False
    with gear.exclusive_combat_action(client, blocking=False) as acquired:
        gear._require(acquired, "busy")
        gear._safe(client, anchor)
        slots, selected = gear._read_pack(client)
        index = inventory._PLAYER_ARMOR_CONTAINER_SLOTS[piece]
        gear._require(slots[index] == prior, "worn_piece_changed")
        inputs, cover = _inputs(slots, selected, piece, item, prior)
        gear._require(inputs, "spare_changed")
        if cover:
            slots, inputs = _stage_worn(client, slots, selected, index, piece, prior, cover, item)
            prior = slots[index]
            gear._safe(client, anchor)
        if len(inputs) == 2:
            gear._combine(client, slots, selected, inputs)
            slots, _ = gear._read_pack(client)
        ready = _choose(slots[9:45], item)
        gear._require(len(ready) == 1, "repair_below_reserve")
        chosen = ready[0]
        gear._require(slots[index] == prior, "worn_piece_changed")
        gear._safe(client, anchor)
        source = chosen["slot"]
        swap_armor_in(client, piece, dict(chosen, slot=source - 36 if source >= 36 else source))
        worn = gear._inventory(client)[inventory._PLAYER_ARMOR_CONTAINER_SLOTS[piece]]
        gear._require(gear._without_slot(worn) == gear._without_slot(chosen)
                      and inventory.armor_piece_is_durable(client, item), "equip_unverified")
        emit_diagnostic("pearl_armor", item=item, repaired=len(inputs) == 2, remaining=_uses(worn),
                        reason="equipped")
        return True


def _reason(exc):
    code = str(exc)
    return code if isinstance(exc, ValueError) and code.isidentifier() and len(code) < 64 else type(exc).__name__


def equip_home_spares(client, state):
    """Stop after two verified swaps. Never continue through an uncertain click."""
    anchor = _base_anchor(state)
    if not anchor or pearl_recovery._pending(client):
        emit_diagnostic("pearl_armor", reason="no_home" if not anchor else "recovery_pending")
        return 0
    try:
        gear._safe(client, anchor)
        slots, _ = gear._read_pack(client)
    except INTERRUPTS:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError, OSError) as exc:
        emit_diagnostic("pearl_armor", reason=_reason(exc))
        return 0
    replaced = 0
    for piece in ("leggings", "chestplate", "boots", "helmet"):
        worn = slots[inventory._PLAYER_ARMOR_CONTAINER_SLOTS[piece]]
        item = "minecraft:iron_" + piece
        copper = (worn["id"] == "minecraft:copper_" + piece and worn["count"] == 1
                  and worn.get("plain_for_repair") is True)
        if worn["count"] and not copper and (worn["id"] != item or not gear._plain(worn) or _uses(worn) >= MINIMUM):
            continue
        try:
            replaced += int(_replace(client, state, anchor, piece, item, worn))
        except INTERRUPTS:
            raise
        except sqlite3.Error:
            emit_diagnostic("pearl_armor", item=item, reason="catalog_unavailable")
            return replaced
        except Exception as exc:
            emit_diagnostic("pearl_armor", item=item, reason=_reason(exc))
            raise PacingHoldRequired("recheck pearl armor after uncertain home action") from exc
        if replaced == 2:
            break
    return replaced


def prepare_home_armor(client, state):
    """Recover from a stranded iron search before starting another one."""
    from ..common.food_workstation import _fresh_safe_position
    from ..common.navigation import recovery_goto
    from ..common.tunnel_return import legacy_return_due
    from .armor_upkeep import worn_out_pieces
    from .pack_upkeep import _at_home

    if pearl_recovery._pending(client):
        return False
    anchor = _base_anchor(state)
    if not anchor:
        return True
    here = _fresh_safe_position(client, require_grounded=True)
    if here is None:
        return False
    if dist(here, anchor) > 128:
        return True
    record = state.custom_data.get("iron_stockpile")
    if _at_home(here, anchor) and here[1] >= anchor[1] - 1:
        state.custom_data.pop("pearl_ascent_pending", None)
        if isinstance(record, dict):
            record["return_pending"] = False
    # Shelter travel disallows excavation. Leave deep mines before scouting,
    # even when the last mining operation already restored the whole kit.
    returning = (isinstance(record, dict) and record.get("return_pending") is True) or legacy_return_due(state)
    if anchor[1] - here[1] >= 16 or state.custom_data.get("pearl_ascent_pending") or returning:
        from ..common.pearl_egress import recover_to_surface
        from .base_wall import wall_bounds

        state.custom_data["pearl_ascent_pending"] = True
        context = (state,) if returning else ()
        if not recover_to_surface(client, anchor, wall_bounds(state), *context):
            receipt = getattr(client, "_pearl_departure_receipt", None)
            if receipt is not None:
                state.custom_data["pearl_departure_receipt"] = list(receipt)
                client._pearl_departure_receipt = None
            return False
        here = _fresh_safe_position(client, require_grounded=True)
        if here is None or anchor[1] - here[1] >= 16:
            return False
        state.custom_data.pop("pearl_ascent_pending", None)
    from .pearl_armor_kit import gaps
    restock = state.custom_data.get("pearl_build_shortage") is True
    if not (restock or needs_resupply(state) or state.custom_data.get("pearl_return_for_space")
            or worn_out_pieces(client) or gaps(client)):
        return True
    if not _at_home(here, anchor):
        if restock and dist(here, anchor) > NIGHT_WALK:
            from ..common.pearl_shelter import build_window
            from ..common.path_lighting import _read

            if not build_window(_read(client, "get_state"), starting=True):
                raise PacingHoldRequired("shelter restock needs clear daylight")
        emit_diagnostic("pearl_armor", reason="return_for_repairs")
        if not recovery_goto(client, *anchor, radius=3, tolerance=3, timeout=90,
                             route_guard=lambda s: s.get("dimension") == gear.OVERWORLD):
            return False
        if not _at_home(_fresh_safe_position(client, require_grounded=True), anchor):
            return False
    equip_home_spares(client, state)
    return True
