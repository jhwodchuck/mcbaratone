"""Guarded villager job-site assignment and one-trade profession locking."""

from __future__ import annotations

import math
import time
from typing import Any, Callable
from .inventory import select_item
from .villager import establish_villager_profession

from . import utility_blocks
from .villager import VILLAGER_WORKSTATIONS, VILLAGER_WORKSTATION_BLOCKS


def _data(value: Any) -> dict:
    if utility_blocks.response_data(value) is None:
        raise RuntimeError("Bridge returned an invalid response")
    nested = value.get("data")
    return nested if isinstance(nested, dict) else value


def _villagers(client):
    result = _data(client.transport.dispatch("get_entities", {"radius": 32}))
    entities = result.get("entities")
    if not isinstance(entities, list):
        raise RuntimeError("Villager observations unavailable")
    return [e for e in entities if isinstance(e, dict) and e.get("type") == "minecraft:villager"]


def _target(client, uid):
    matches = [e for e in _villagers(client) if e.get("uuid") == uid]
    if len(matches) != 1:
        raise RuntimeError("Villager UUID is missing or ambiguous")
    e = matches[0]
    pos = e.get("position")
    if (
        not isinstance(e.get("is_baby"), bool)
        or e["is_baby"]
        or not isinstance(e.get("profession"), str)
        or not e["profession"]
        or not isinstance(pos, dict)
    ):
        raise RuntimeError("Villager identity or eligibility evidence is incomplete")
    xyz = tuple(float(pos.get(k, float("nan"))) for k in ("x", "y", "z"))
    if not all(math.isfinite(v) for v in xyz):
        raise RuntimeError("Villager position is malformed")
    return e


def _block(client, pos):
    return utility_blocks.inspect_block(client, *pos)


_SITE_TO_PROFESSION = {"cauldron": "leatherworker"}
for _profession, _site_id in VILLAGER_WORKSTATIONS.items():
    _SITE_TO_PROFESSION.setdefault(_site_id.removeprefix("minecraft:"), _profession)


def _site_ids(family):
    resolved = utility_blocks.resolve_block(family)
    if resolved is None or family not in _SITE_TO_PROFESSION:
        raise ValueError("family must be a canonical villager workstation family")
    profession = _SITE_TO_PROFESSION[family]
    ids = VILLAGER_WORKSTATION_BLOCKS[profession]
    ids = (ids,) if isinstance(ids, str) else tuple(ids)
    return profession, tuple(
        block_id for block_id in ids if block_id in resolved.ids or profession == "leatherworker"
    )


def _near(position, site, radius=8):
    return math.dist(position, site) <= radius


def _open_merchant(client, entity):
    interaction = _data(
        client.transport.dispatch(
            "entity_interact",
            {
                "action": "interact",
                "entity_id": entity["id"],
                "max_distance": 6.0,
            },
        )
    )
    if not (interaction.get("accepted") is True or interaction.get("success") is True):
        raise RuntimeError("Merchant interaction was not accepted")
    deadline = time.monotonic() + 3
    while True:
        screen = _data(client.transport.dispatch("get_screen", {}))
        if (
            "merchant" in str(screen.get("type", "")).lower()
            and type(screen.get("sync_id")) is int
            and screen["sync_id"] > 0
            and screen.get("cursor_empty") is True
            and screen.get("merchant_offers")
        ):
            return screen
        if time.monotonic() >= deadline:
            raise RuntimeError("Merchant offers are unavailable")
        time.sleep(0.1)


def _close_merchant(client):
    client.transport.dispatch("close_screen", {})
    deadline = time.monotonic() + 2
    while True:
        screen = _data(client.transport.dispatch("get_screen", {}))
        if screen.get("sync_id") == 0 and screen.get("cursor_empty") is True:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("Merchant menu did not close; reconcile before continuing")
        time.sleep(0.1)


def _empty_hand(client):
    inventory = _data(client.transport.dispatch("get_inventory", {}))
    slots = inventory.get("inventory")
    selected = inventory.get("selected_slot")
    if not isinstance(slots, list) or type(selected) is not int:
        raise RuntimeError("Cannot verify hotbar selection")
    current = next(
        (row for row in slots if isinstance(row, dict) and row.get("slot") == selected), None
    )
    if isinstance(current, dict) and current.get("id") == "minecraft:air" and current.get("count") == 0:
        return
    empty = next(
        (
            row
            for row in slots
            if isinstance(row, dict)
            and type(row.get("slot")) is int
            and 0 <= row["slot"] <= 8
            and row.get("id") == "minecraft:air"
            and row.get("count") == 0
        ),
        None,
    )
    if empty is None:
        raise RuntimeError("Villager interaction requires an empty hotbar slot")
    client.transport.dispatch("select_slot", {"slot": empty["slot"]})
    verified = _data(client.transport.dispatch("get_inventory", {}))
    if verified.get("selected_slot") != empty["slot"]:
        raise RuntimeError("Empty hand selection did not verify")
    selected_item = next(
        (
            row
            for row in verified.get("inventory", [])
            if isinstance(row, dict) and row.get("slot") == empty["slot"]
        ),
        None,
    )
    if (
        not isinstance(selected_item, dict)
        or selected_item.get("id") != "minecraft:air"
        or selected_item.get("count") != 0
    ):
        raise RuntimeError("Selected hotbar slot is not empty")


def _count(items, item_id):
    if not isinstance(items, list):
        return 0
    return sum(
        v.get("count", 0)
        for v in items
        if isinstance(v, dict) and v.get("id") == item_id and type(v.get("count")) is int
    )


def _await_assignment(client, job, guard, uid, site, observed_site, profession, profession_family, placed):
    """Wait for an unemployed villager to take the job site's profession."""
    if placed and profession == profession_family:
        return {
            "verified": True,
            "evidence": {
                "villager_uuid": uid,
                "profession": profession,
                "workstation": observed_site["id"],
                "position": list(site),
                "poi_ownership_verified": False,
            },
        }
    if profession not in {"none", "unemployed"}:
        raise RuntimeError("Villager is already employed; assignment refused")
    deadline = time.monotonic() + min(60.0, max(0.0, float(job.get("timeout", 30))))
    while True:
        guard()
        entity = _target(client, uid)
        profession = str(entity["profession"]).removeprefix("minecraft:")
        if profession == profession_family:
            return {
                "verified": True,
                "evidence": {
                    "villager_uuid": uid,
                    "profession": profession,
                    "workstation": observed_site["id"],
                    "position": list(site),
                    "poi_ownership_verified": False,
                },
            }
        if profession not in {"none", "unemployed"}:
            raise RuntimeError("Villager acquired a different profession")
        if time.monotonic() >= deadline:
            raise TimeoutError("Profession assignment was not observed")
        time.sleep(0.5)


def run_villager(client, job: dict, *, guard: Callable[[], None]) -> dict:
    """Run `assign`, `lock`, or one explicitly-budgeted `trade` operation.

    Job fields: family, position [x,y,z], action, villager_uuid. `trade` also
    requires offer_index, expected_result_id and expected_payment_ids. Assignment
    observes game-managed association; it cannot prove server POI ownership.
    """
    if not isinstance(job, dict) or not callable(guard):
        raise ValueError("job and safety guard are required")
    family = job.get("family")
    action = job.get("action")
    uid = job.get("villager_uuid")
    position = job.get("position")
    if action not in {"assign", "lock", "trade"}:
        raise ValueError("Unsupported villager family or action")
    if not isinstance(uid, str) or not uid or not isinstance(position, list) or len(position) != 3:
        raise ValueError("Villager UUID and exact job-site position are required")
    if any(type(v) is not int for v in position):
        raise ValueError("Job-site coordinates must be integers")
    site = tuple(position)
    profession_family, allowed_ids = _site_ids(family)
    observed_site = _block(client, site)
    if not observed_site:
        raise RuntimeError("Exact job-site block could not be read")
    placed = action == "assign" and observed_site.get("id") == "minecraft:air"
    if placed:
        guard()
        if not select_item(client, VILLAGER_WORKSTATIONS[profession_family], allow_swap=True):
            raise RuntimeError("Job-site item unavailable")
        guard()
        if establish_villager_profession(client, uid, profession_family, *site) is None:
            raise RuntimeError("Safe job-site placement and profession establishment failed")
        observed_site = _block(client, site)
    if observed_site.get("id") not in allowed_ids:
        raise RuntimeError("Expected job site not observed at exact position")
    entity = _target(client, uid)
    entity_pos = tuple(float(entity["position"][k]) for k in ("x", "y", "z"))
    if not _near(entity_pos, site):
        raise RuntimeError("Villager is outside job-site association range")
    profession = str(entity["profession"]).removeprefix("minecraft:")
    villager_level_before = entity.get("level")

    if action == "assign":
        return _await_assignment(client, job, guard, uid, site, observed_site, profession, profession_family, placed)

    if profession != profession_family:
        raise RuntimeError("Villager profession does not match the requested trade family")
    if type(job.get("offer_index")) is not int or job["offer_index"] < 0:
        raise ValueError("An explicit nonnegative offer_index is required")
    expected_id = job.get("expected_result_id")
    payments = job.get("expected_payment_ids")
    caps = job.get("payment_caps")
    if (
        not isinstance(expected_id, str)
        or not expected_id.startswith("minecraft:")
        or not isinstance(payments, list)
        or not payments
        or any(not isinstance(p, str) or not p.startswith("minecraft:") for p in payments)
        or not isinstance(caps, dict)
        or any(p not in caps or type(caps[p]) is not int or caps[p] <= 0 for p in payments)
    ):
        raise ValueError("Expected result and payment IDs are required")

    # Revalidate the exact UUID immediately before opening a menu and consuming resources.
    guard()
    _empty_hand(client)
    entity = _target(client, uid)
    screen = _open_merchant(client, entity)
    offers = screen["merchant_offers"]
    index = job["offer_index"]
    if index >= len(offers):
        raise RuntimeError("Requested offer is not available")
    offer = offers[index]
    if not isinstance(offer, dict) or offer.get("disabled") is True:
        raise RuntimeError("Requested offer is disabled or malformed")
    result = offer.get("result")
    if not isinstance(result, dict) or result.get("id") != expected_id:
        raise RuntimeError("Requested offer result does not match expectations")
    raw_costs = [offer.get("cost_a"), offer.get("cost_b")]
    raw_costs = [c for c in raw_costs if isinstance(c, dict) and c.get("id") != "minecraft:air"]
    if not raw_costs or any(
        c.get("id") not in payments or type(c.get("count")) is not int or c["count"] <= 0
        for c in raw_costs
    ):
        raise RuntimeError("Offer payment evidence does not match caller budget")
    costs_by_id = {}
    for cost in raw_costs:
        costs_by_id[cost["id"]] = costs_by_id.get(cost["id"], 0) + cost["count"]
    if any(item_id not in caps or count > caps[item_id] for item_id, count in costs_by_id.items()):
        raise RuntimeError("Offer cost exceeds explicit per-item payment cap")
    costs = [{"id": item_id, "count": count} for item_id, count in costs_by_id.items()]
    uses_before = offer.get("uses")
    if type(uses_before) is not int or uses_before < 0:
        raise RuntimeError("Offer usage count unavailable")
    before_inv = _data(client.transport.dispatch("get_inventory", {}))
    before_count = _count(before_inv.get("inventory"), expected_id)
    before_payments = {c["id"]: _count(before_inv.get("inventory"), c["id"]) for c in costs}
    if any(before_payments[c["id"]] < c["count"] for c in costs):
        raise RuntimeError("Payment budget is not present in inventory")
    guard()
    entity = _target(client, uid)
    if str(entity["profession"]).removeprefix("minecraft:") != profession_family:
        raise RuntimeError("Villager changed profession before trade")
    try:
        selected = _data(
            client.transport.dispatch(
                "select_trade",
                {"index": index, "count": 1, "sync_id": screen["sync_id"], "expected_offer": offer},
            )
        )
    except Exception as exc:
        raise RuntimeError("Trade completion unconfirmed; do not retry") from exc
    if (
        selected.get("success") is False
        or selected.get("completed_count") != 1
        or selected.get("uses_before") != uses_before
        or selected.get("uses_after") != uses_before + 1
        or selected.get("sync_id") != screen.get("sync_id")
        or selected.get("selected_index") != index
        or selected.get("requested_count") != 1
    ):
        try:
            _close_merchant(client)
        except Exception:
            pass
        raise RuntimeError("Trade completion unconfirmed; do not retry")
    after_inv = _data(client.transport.dispatch("get_inventory", {}))
    gained = _count(after_inv.get("inventory"), expected_id) - before_count
    acquired = selected.get("acquired_results")
    selected_offer = selected.get("selected_offer")
    uses_after = selected.get("uses_after")
    payment_consumed = all(
        before_payments[c["id"]] - _count(after_inv.get("inventory"), c["id"]) == c["count"]
        for c in costs
    )
    selected_result = acquired[0] if isinstance(acquired, list) and acquired else {}
    final_entity = _target(client, uid)
    final_level = final_entity.get("level")
    _close_merchant(client)
    if (
        gained < int(result.get("count", 1))
        or not isinstance(selected_result, dict)
        or selected_result.get("id") != expected_id
        or uses_after != uses_before + 1
        or not payment_consumed
        or not isinstance(selected_offer, dict)
        or selected_offer.get("result", {}).get("id") != expected_id
        or type(villager_level_before) is not int
        or type(final_level) is not int
        or final_level < villager_level_before
    ):
        raise RuntimeError(
            "Trade lacks verified offer-use, payment, or inventory-gain evidence; do not retry"
        )
    return {
        "verified": True,
        "evidence": {
            "villager_uuid": uid,
            "profession": profession_family,
            "offer_index": index,
            "uses_before": uses_before,
            "uses_after": uses_after,
            "villager_level_before": villager_level_before,
            "villager_level_after": final_level,
            "offer_xp": offer.get("xp"),
            "offer_reward_exp": offer.get("reward_exp"),
            "payments": costs,
            "payment_consumed": True,
            "result_id": expected_id,
            "inventory_gain": gained,
            "acquired_results": acquired,
        },
    }
