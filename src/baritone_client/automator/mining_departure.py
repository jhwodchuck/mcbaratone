"""Verify the physical kit after torch crafting, before entering the mine."""

from ..inventory_evidence import observed_free_slots


def prepare_reserve(client, state, kind, early_gold=False):
    from ..common import escape_kit
    from . import iron_stockpile, pack_upkeep
    from .mining_gates import departure_stock

    if not escape_kit.prepare(client, state, gold=kind == "gold"):
        return "mine escape kit incomplete"
    if not pack_upkeep.prepare_departure(client, state):
        return "not enough verified inventory space for mining"
    if not escape_kit.ready(client, gold=kind == "gold"):
        return "mine escape kit changed during packing"
    free = observed_free_slots(client.transport.dispatch("get_inventory", {}))
    if free is None or free < iron_stockpile.ROOM_WANTED:
        return "not enough verified inventory space after packing"
    if kind == "gold" and not iron_stockpile._gold_pickaxe_ready(client, reserve=early_gold):
        return "gold pickaxe changed during packing"
    stock, reason = departure_stock(client, state, None)
    if stock is None:
        return f"unsafe after mine preparation ({reason})"
    return ""
