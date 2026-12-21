"""Reconcile a single earned emerald without selecting or repeating an offer."""

import math
import os
import time

from ..common import merchant_visit as merchant, pearl_market as market, pearl_shelter, utility_villagers
from ..common.combat_action import exclusive_combat_action
from ..common.path_lighting import _read
from ..common.tunnel_travel_defense import _finite_vector
from ..observability import emit_diagnostic

APPROVED_AT = "MCBARATONE_RECONCILE_EARNED_AT"


def authorized(book, now, lifetime):
    """Older checkpoints lack an offer snapshot. Require explicit approval for that order."""
    order = book["pending"]
    if not isinstance(order, dict) or not book.get("world"):
        return False
    uid = order.get("villager")
    if not isinstance(uid, str) or not uid:
        return False
    known = book["merchants"].get(uid)
    if not isinstance(known, dict) or not pearl_shelter._point(known.get("position")):
        return False
    at, seen = order.get("at"), known.get("seen")
    if (any(type(v) not in (float, int) or not math.isfinite(v) for v in (at, seen))
            or not 0 < seen <= at <= now or at - seen > 10):
        return False
    item = order.get("payment")
    if (not market.natural(known.get("xp")) or not market.natural(known.get("level"))
            or not 1 <= known["level"] <= 5 or not isinstance(known.get("buys"), list)
            or not isinstance(item, str) or known["buys"].count(item) != 1
            or not all(market.natural(order.get(k)) for k in ("price", "quantity", "paid_before", "before"))
            or not 0 < order["price"] <= market.BUYS.get(known.get("profession"), {}).get(item, 0)
            or order["paid_before"] - order["price"] < market.KEEP.get(item, 0)
            or order.get("result") != market.GEM or order["quantity"] != 1 or order["before"] >= 64):
        return False
    if "earn_evidence" not in order:
        return os.environ.get(APPROVED_AT) == str(at)
    evidence = order["earn_evidence"]
    return (now - seen < lifetime and isinstance(evidence, dict)
            and all(market.natural(evidence.get(k)) for k in ("xp", "index", "uses"))
            and evidence["xp"] > 0)


def _inventory(client, order):
    counts, free, raw = merchant.pack(client)
    if (counts[market.GEM] != order["before"] + 1
            or counts[order["payment"]] != order["paid_before"] - order["price"]
            or any(r.get("plain_for_feed") is not True for r in raw["inventory"]
                   if r["id"] in (market.GEM, order["payment"]))):
        raise ValueError("pending_inventory_mismatch")
    return counts, free


def travel_pack(client, book):
    counts, free = _inventory(client, book["pending"])
    if free < 6 or market.reserve_count(counts) < 32:
        raise ValueError("travel_reserve")
    return counts


def _same_price(row, order):
    if row["cost_a"]["count"] == order["price"]:
        return True
    # A later reputation discount can lower the displayed price. Require the
    # original full price and an exact explanation for the difference.
    base = row.get("base_cost_a", {})
    special, demand = row.get("special_price"), row.get("demand")
    return (base.get("id") == order["payment"] and base.get("plain_for_feed") is True
            and market.natural(base.get("count")) and base["count"] == order["price"]
            and type(demand) is int and demand <= 0 and type(special) is int and special < 0
            and base["count"] + special == row["cost_a"]["count"])


def _verify(screen, order, known):
    observed = market.describe(screen, known["profession"])
    matches = [r for r in market.offers(screen) if r["cost_a"]["id"] == order["payment"]
               and not r["cost_b"]["count"] and r["result"]["id"] == market.GEM]
    if len(matches) != 1:
        raise ValueError("pending_offer_ambiguous")
    row = matches[0]
    if (not _same_price(row, order) or row["result"]["count"] != 1
            or not row["xp"] or observed["xp"] != known["xp"] + row["xp"]
            or observed["level"] not in (known["level"], known["level"] + 1)):
        raise ValueError("pending_offer_mismatch")
    # Restocks reset uses, but cannot erase villager XP. Never accept extra uses.
    evidence = order.get("earn_evidence")
    if evidence:
        reset_before_sale = (row["uses"] == 1 and market.natural(evidence.get("max_uses"))
                             and evidence["max_uses"] == row["max_uses"] and merchant._restocked(evidence, row))
        if (row["index"] != evidence["index"] or row["xp"] != evidence["xp"]
                or evidence["uses"] >= row["max_uses"]
                or (row["uses"] not in (0, evidence["uses"] + 1) and not reset_before_sale)):
            raise ValueError("pending_offer_changed")
    return observed


def confirm(client, villager, book, guard, checkpoint):
    """Only re-open the exact merchant. No input autofill or result click."""
    order = book["pending"]
    uid = order["villager"]
    known = book["merchants"][uid]
    role = known["profession"]
    if villager["uuid"] != uid or merchant.profession(villager) != role:
        raise ValueError("pending_merchant_changed")
    with exclusive_combat_action(client, blocking=False, wait_seconds=.2) as acquired:
        if not acquired:
            raise ValueError("controls_busy")
        guard()
        menu = _read(client, "get_screen")
        if menu.get("sync_id") != 0 or menu.get("cursor_empty") is not True:
            raise ValueError("busy_screen")
        _inventory(client, order)
        merchant._check(client, villager)
        merchant._hand(client)
        entity = merchant._check(client, villager)
        sync = None
        try:
            screen = utility_villagers._open_merchant(client, entity)
            sync = screen["sync_id"]
            observed = _verify(screen, order, known)
            if merchant._check(client, entity)["level"] != observed["level"]:
                raise ValueError("level_changed")
        finally:
            merchant._close(client, sync)
        guard()
        _inventory(client, order)
        position = list(map(math.floor, _finite_vector(entity["position"])))
        book["merchants"][uid] = dict(known, **observed, seen=time.time(), position=position)
        del book["pending"]
        try:
            checkpoint()
        except BaseException:
            book["merchants"][uid] = known
            book["pending"] = order
            raise
        emit_diagnostic("villager_offer", villager=uid, profession=role, **observed)
        if role == "cleric" and observed["level"] > known["level"]:
            emit_diagnostic("villager_level", villager=uid, profession=role, previous=known["level"],
                            level=observed["level"], xp=observed["xp"])
