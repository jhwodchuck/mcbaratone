"""One guarded merchant interaction. Close the menu before measuring payments."""

from collections import Counter
import math
import time

from ..inventory_evidence import observed_free_slots
from ..observability import emit_diagnostic
from . import pearl_market as market, pearl_combat, utility_villagers
from .combat_action import exclusive_combat_action
from .defense import assess_threats
from .path_lighting import _read
from .tunnel_travel_defense import _finite_vector

VILLAGER = "minecraft:villager"


def pack(client):
    raw = _read(client, "get_inventory")
    free = observed_free_slots(raw)
    if free is None:
        raise ValueError("unverified_pack")
    counts = Counter()
    for row in raw["inventory"]:
        if row["count"]:
            counts[row["id"]] += row["count"]
    return counts, free, raw


def profession(row):
    name = row.get("profession")
    if (row.get("type") != VILLAGER or row.get("is_baby") is not False
            or row.get("is_living") is not True or not isinstance(name, str)
            or not market.natural(row.get("level")) or not 1 <= row["level"] <= 5
            or not market.natural(row.get("id")) or not isinstance(row.get("uuid"), str) or not row["uuid"]
            or not _finite_vector(row.get("position"))):
        return None
    return name.removeprefix("minecraft:")


def nearby(client):
    data = _read(client, "get_entities", radius=96)
    rows = data["entities"]
    if (data.get("radius") != 96 or not market.natural(data.get("skipped_count")) or data["skipped_count"]
            or data.get("serialization_errors") or not isinstance(rows, list)
            or not market.natural(data.get("count")) or data["count"] != len(rows)):
        raise ValueError("incomplete_village_scan")
    found = [r for r in rows if profession(r) in market.BUYS]
    if len({r["uuid"] for r in found}) != len(found) or len({r["id"] for r in found}) != len(found):
        raise ValueError("duplicate_merchant")
    return found


def _check(client, villager):
    player, rows = pearl_combat._frame(client, 16)
    matched = [r for r in rows if r["uuid"] == villager["uuid"]]
    if (player.get("dimension") != "minecraft:overworld" or player.get("game_mode") != "survival"
            or player.get("is_on_ground") is not True or not 16 <= player["health"] <= 20
            or not 14 <= player["food_level"] <= 20
            or any(player.get(k) is not False for k in
                   ("is_dead", "on_fire", "eyes_in_water", "is_pathing", "path_calculating", "is_using_item"))
            or any(r["type"] == "minecraft:player" for r in rows) or assess_threats(rows, player)
            or len(matched) != 1 or matched[0]["id"] != villager["id"]
            or profession(matched[0]) != profession(villager) or matched[0].get("can_see_player") is not True
            or matched[0]["distance"] > 3 or math.dist(_finite_vector(player["position"]),
                                                      _finite_vector(matched[0]["position"])) > 3):
        raise ValueError("merchant_or_stand_changed")
    return matched[0]


def _hand(client):
    # An unloaded hotbar slot is not evidence of an empty hand.
    _, _, raw = pack(client)
    if not any(row["slot"] < 9 and not row["count"] for row in raw["inventory"]):
        empty = next((r["slot"] for r in raw["inventory"] if r["slot"] >= 9 and not r["count"]), None)
        if empty is None:
            raise ValueError("pack_full")
        _read(client, "inventory_click", slot=empty, type="SWAP", button=8, sync_id=0)
        if not any(row["slot"] == 8 and not row["count"] for row in pack(client)[2]["inventory"]):
            raise ValueError("no_empty_hand")
    utility_villagers._empty_hand(client)


def _close(client, sync):
    live = _read(client, "get_screen")
    if live.get("sync_id") == 0 and live.get("cursor_empty") is True:
        return
    if (live.get("type") != "MerchantMenu" or live.get("cursor_empty") is not True
            or sync is None or live.get("sync_id") != sync):
        raise ValueError("foreign_screen")
    utility_villagers._close_merchant(client)


def _select(client, order, sync, hotbar, xp_before):
    """Autofill only. A quick move from the result can spend the entire payment stack."""
    import struct

    offer = order.offer
    # Gson compares the original Java float with the parsed JSON double.
    expected = dict(offer)
    if "price_multiplier" in expected:
        expected["price_multiplier"] = struct.unpack(">f", struct.pack(">f", expected["price_multiplier"]))[0]
    row = _read(client, "select_trade", index=offer["index"], count=0, sync_id=sync, expected_offer=expected)
    required = dict(sync_id=sync, selected_index=offer["index"], requested_count=0, completed_count=0,
                    uses_before=offer["uses"], uses_after=offer["uses"])
    if (not all(market.natural(row.get(k)) and row[k] == v for k, v in required.items())
            or row.get("selected_offer") != offer or row.get("inputs_autofilled") is not True
            or row.get("selection_packet_sent") is not True or row.get("acquired_results") != []):
        raise ValueError("selection_unknown")
    for attempt in range(8):
        if attempt:
            time.sleep(.1)
        menu = _read(client, "get_screen")
        if (market.offers(menu)[offer["index"]] != offer or menu["sync_id"] != sync
                or menu["merchant"]["trader_xp"] != xp_before):
            raise ValueError("offer_changed")
        slots = _slots(menu)
        if (slots[0]["id"] == order.payment and slots[0]["count"] >= order.price
                and slots[0].get("plain_for_feed") is True and _empty(slots[1])
                and _matches(slots[2], order) and _empty(slots[30 + hotbar])):
            return
    raise ValueError("trade_inputs_unverified")


def _slots(menu):
    slots = menu["slots"]
    if len(slots) != 39 or any(r["slot"] != i for i, r in enumerate(slots)):
        raise ValueError("merchant_slots_changed")
    return slots


def _empty(row):
    return row["id"] == "minecraft:air" and row["count"] == 0


def _matches(row, order):
    return (row["id"] == order.result and row["count"] == order.quantity
            and row.get("plain_for_feed") is True)


def _restocked(before, after):
    # Vanilla updates demand from uses before resetting all counters. The sale
    # can fall on either side of that reset. Unchanged demand proves nothing.
    remaining = after["uses"]
    if (remaining not in (0, 1) or before["xp"] <= 0
            or type(before.get("demand")) is not int or type(after.get("demand")) is not int
            or before["demand"] == after["demand"]):
        return False
    consumed = before["uses"] + 1 - remaining
    return after["demand"] == before["demand"] + 2 * consumed - before["max_uses"]


def _same_terms(offer, row):
    return all(row.get(key) == offer.get(key)
               for key in ("cost_a", "cost_b", "base_cost_a", "result", "max_uses", "xp", "price_multiplier"))


def _receipt_xp(client, offer, sync, xp_before):
    """Poll observations only. A stale counter must never trigger another swap."""
    expected = xp_before + offer["xp"]
    for attempt in range(6):
        if attempt:
            time.sleep(.1)
        screen = _read(client, "get_screen")
        rows = market.offers(screen)
        row = rows[offer["index"]]
        xp = screen["merchant"]["trader_xp"]
        if screen["sync_id"] != sync or not _same_terms(offer, row):
            status = "offer_changed"
            break
        if xp == expected:
            if row["uses"] == offer["uses"] + 1:
                return xp
            if _restocked(offer, row):
                status = "restocked"
                break
        # A server restock can replace the client's offers without changing
        # the output slot's active offer. The swap then increments the old
        # object. Require a fresh server menu before crediting this sale.
        if (row["uses"] == 0 and xp in (xp_before, expected)
                and _restocked(offer, dict(row, uses=1))):
            status = "refresh_required"
            break
        status = "counter_mismatch"
        if xp not in (xp_before, expected) or row["uses"] not in (offer["uses"], offer["uses"] + 1):
            break
    emit_diagnostic("villager_receipt", status=status, uses_before=offer["uses"], uses_after=row["uses"],
                    xp_before=xp_before, xp_after=xp, demand_before=offer.get("demand"),
                    demand_after=row.get("demand"))
    if status == "refresh_required":
        return None
    if status != "restocked":
        raise ValueError("trade_receipt_unknown")
    return xp


def _refresh_receipt(client, entity, guard, offer, previous_sync, xp_before):
    guard()
    screen = _read(client, "get_screen")
    if screen.get("sync_id") != 0 or screen.get("cursor_empty") is not True:
        raise ValueError("busy_screen")
    _check(client, entity)
    _hand(client)
    current = _check(client, entity)
    sync = None
    try:
        menu = utility_villagers._open_merchant(client, current)
        sync = menu["sync_id"]
        row = market.offers(menu)[offer["index"]]
        xp = menu["merchant"]["trader_xp"]
        _check(client, entity)
        if (sync == previous_sync or not _same_terms(offer, row) or xp != xp_before + offer["xp"]
                or row["uses"] != 1 or not _restocked(offer, row)):
            raise ValueError("trade_receipt_unknown")
        return xp
    finally:
        _close(client, sync)


def _take(client, order, sync, hotbar, xp_before):
    # SWAP into the verified empty selected hotbar slot takes exactly one result.
    receipt = _read(client, "inventory_click", slot=2, type="SWAP", button=hotbar, sync_id=sync)
    before, after = receipt["before"], receipt["after"]
    if (receipt.get("clicked") is not True or receipt.get("postcondition_verified") is not True
            or receipt.get("action_status") != "observed_complete" or receipt.get("slot") != 2
            or any(m["sync_id"] != sync or m["menu_type"] != "MerchantMenu" or not _empty(m["cursor"])
                   for m in (before, after))):
        raise ValueError("trade_click_unknown")
    old, new = _slots(before), _slots(after)
    if (not _empty(old[30 + hotbar]) or not _matches(new[30 + hotbar], order)
            or not _matches(old[2], order) or old[0]["id"] != order.payment
            or old[0]["count"] - new[0]["count"] != order.price or not _empty(old[1])):
        raise ValueError("trade_delta_unknown")
    return _receipt_xp(client, order.offer, sync, xp_before)


def _stack_output(client, order, hotbar, after):
    """Merge only the acquired hotbar stack, after the merchant menu closed."""
    screen = _read(client, "get_screen")
    if (screen.get("type") != "InventoryMenu" or screen.get("sync_id") != 0
            or screen.get("cursor_empty") is not True or screen.get("total_slots") != 46):
        return
    slots = screen["slots"]
    if (_matches(slots[36 + hotbar], order) and any(
            _empty(r) or (r["id"] == order.result and r.get("plain_for_feed") is True
                          and r["count"] + order.quantity <= r["max_count"]) for r in slots[9:36])):
        _read(client, "inventory_click", slot=36 + hotbar, type="QUICK_MOVE", button=0, sync_id=0)
        if pack(client)[0] != after:
            raise ValueError("trade_stack_unverified")


def _confirmed_pack(client, before, order):
    # The server can take several ticks to return merchant input-slot change.
    for attempt in range(8):
        if attempt:
            time.sleep(.15)
        counts, _, _ = pack(client)
        if (counts[order.result] - before[order.result] == order.quantity
                and before[order.payment] - counts[order.payment] == order.price):
            return counts
    raise ValueError("trade_delta_unknown")


def transact(client, villager, book, target, guard, checkpoint):
    """Authorize exactly one offer. Uncertain outcomes persist across restarts."""
    role, uid = profession(villager), villager["uuid"]
    if role not in market.BUYS or "pending" in book:
        raise ValueError("trade_not_authorized")
    with exclusive_combat_action(client, blocking=False, wait_seconds=.2) as acquired:
        if not acquired:
            raise ValueError("controls_busy")
        guard()
        menu = _read(client, "get_screen")
        if menu.get("sync_id") != 0 or menu.get("cursor_empty") is not True:
            raise ValueError("busy_screen")
        _check(client, villager)
        _hand(client)
        entity = _check(client, villager)
        before, free, raw = pack(client)
        if free < 2:
            raise ValueError("trade_pack_full")
        sync = None
        try:
            screen = utility_villagers._open_merchant(client, entity)
            sync = screen["sync_id"]
            observed = market.describe(screen, role)
            current = _check(client, entity)
            if current["level"] != observed["level"]:
                raise ValueError("level_changed")
            known = book["merchants"]
            known[uid] = dict(observed, profession=role, position=list(map(math.floor, _finite_vector(current["position"]))),
                              seen=time.time())
            emit_diagnostic("villager_offer", villager=uid, profession=role, **observed)
            order = market.choose(screen, role, before, target, spent=book["trip"]["spent"],
                                  supplier_known=any(v["sells_pearls"] for v in known.values()))
            if not order:
                return None
            if any(r["id"] == order.payment and r.get("plain_for_feed") is not True for r in raw["inventory"]):
                raise ValueError("nonstandard_payment")
            book["pending"] = dict(villager=uid, payment=order.payment, price=order.price,
                                   result=order.result, quantity=order.quantity, before=before[order.result],
                                   paid_before=before[order.payment], at=time.time())
            if order.purpose == "earn":
                book["pending"]["earn_evidence"] = {
                    key: order.offer.get(key) for key in ("xp", "index", "uses", "max_uses", "demand")
                }
            try:
                checkpoint()
                guard()
                if _check(client, entity)["level"] != observed["level"]:
                    raise ValueError("level_changed")
                current_pack, _, fresh = pack(client)
                hotbar = fresh["selected_slot"]
                if not market.natural(hotbar) or hotbar >= 9 or not any(
                        r["slot"] == hotbar and _empty(r) for r in fresh["inventory"]):
                    raise ValueError("invalid_hotbar")
                if current_pack != before or any(
                        r["id"] == order.payment and r.get("plain_for_feed") is not True for r in fresh["inventory"]):
                    raise ValueError("inventory_changed")
            except Exception:
                book.pop("pending")
                raise
            try:
                _select(client, order, sync, hotbar, observed["xp"])
                guard()
                _check(client, entity)
            except Exception:
                # Selection only fills input slots. No purchase has been sent.
                book.pop("pending")
                raise
            xp = _take(client, order, sync, hotbar, observed["xp"])
        finally:
            _close(client, sync)
        after = _confirmed_pack(client, before, order)
        if xp is None:
            xp = _refresh_receipt(client, entity, guard, order.offer, sync, observed["xp"])
            after = _confirmed_pack(client, before, order)
        if order.purpose == "level":
            book["trip"]["spent"] += order.price
        book["trip"]["trades"] += 1
        known[uid]["xp"] = xp
        book.pop("pending")
        checkpoint()
        emit_diagnostic("villager_trade", villager=uid, profession=role, level=observed["level"],
                        purpose=order.purpose, payment=order.payment, price=order.price, result=order.result,
                        quantity=order.quantity, emeralds=after[market.GEM], pearls=after[market.PEARL], xp=xp)
        _stack_output(client, order, hotbar, after)
        if role == "cleric" and xp >= market.LEVEL_XP.get(observed["level"], math.inf):
            for _ in range(16):
                time.sleep(.25)
                guard()
                level = _check(client, entity)["level"]
                if level > observed["level"]:
                    known[uid]["level"] = level
                    emit_diagnostic("villager_level", villager=uid, profession=role, previous=observed["level"],
                                    level=level, xp=xp)
                    checkpoint()
                    break
            return None
        return order
