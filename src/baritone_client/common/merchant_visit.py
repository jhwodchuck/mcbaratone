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


def _receipt(data, sync, order):
    offer = order.offer
    required = dict(sync_id=sync, selected_index=offer["index"], requested_count=1, completed_count=1,
                    uses_before=offer["uses"], uses_after=offer["uses"] + 1)
    acquired = data.get("acquired_results")
    return (data.get("success") is not False and not data.get("error") and not data.get("failure_reason")
            and all(market.natural(data.get(k)) and data[k] == v for k, v in required.items())
            and isinstance(acquired, list) and len(acquired) == 1
            and acquired[0].get("id") == order.result and market.natural(acquired[0].get("count"))
            and acquired[0]["count"] == order.quantity
            and data["selected_offer"]["result"]["id"] == order.result
            and data["selected_offer"]["uses"] == required["uses_after"])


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
            try:
                checkpoint()
                guard()
                if _check(client, entity)["level"] != observed["level"]:
                    raise ValueError("level_changed")
                current_pack, _, fresh = pack(client)
                if current_pack != before or any(
                        r["id"] == order.payment and r.get("plain_for_feed") is not True for r in fresh["inventory"]):
                    raise ValueError("inventory_changed")
            except Exception:
                book.pop("pending")
                raise
            payload = dict(index=order.offer["index"], count=1, sync_id=sync, expected_offer=order.offer)
            data = client.transport.dispatch("select_trade", payload, timeout=35)
            if data.get("success") is False or data.get("error") or not _receipt(data.get("data", data), sync, order):
                raise ValueError("trade_receipt_unknown")
        finally:
            _close(client, sync)
        after = _confirmed_pack(client, before, order)
        if order.purpose == "level":
            book["trip"]["spent"] += order.price
        book["trip"]["trades"] += 1
        book.pop("pending")
        checkpoint()
        emit_diagnostic("villager_trade", villager=uid, profession=role, level=observed["level"],
                        purpose=order.purpose, payment=order.payment, price=order.price, result=order.result,
                        quantity=order.quantity, emeralds=after[market.GEM], pearls=after[market.PEARL])
        return order
