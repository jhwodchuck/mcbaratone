"""Keep enough pickaxe durability for the return from a managed mine."""

from .tunnel_miner import IRON_TIER_PICKAXES, MINING_PICKAXES, MineAbort, PICKAXE_RETURN_RESERVE


def _picks(raw):
    from ..inventory_evidence import observed_free_slots, unwrap_inventory
    from .resources import PICKAXE_MAX_DAMAGE

    if observed_free_slots(raw) is None:
        raise MineAbort("escape pickaxe reserve unverified")
    for row in unwrap_inventory(raw)["inventory"]:
        item = row["id"]
        if item not in MINING_PICKAXES or row["count"] != 1:
            continue
        maximum, damage = row.get("max_damage"), row.get("damage")
        if (type(maximum) is int and maximum == PICKAXE_MAX_DAMAGE.get(item)
                and type(damage) is int and 0 <= damage < maximum):
            yield maximum - damage, item, row["slot"]


def check_after_use(raw, selected):
    """A dig must leave a pick with a full emergency ascent budget."""
    from .escape_kit import SPARE_USES

    if not any(n - int(slot == selected) >= SPARE_USES for n, _, slot in _picks(raw)):
        raise MineAbort("escape pickaxe reserve")


def _select_working(client, pickaxes, gold, prefer_stone=False):
    """Prefer the most durable pick that can safely spend another use."""
    from .escape_kit import SPARE_USES
    from .inventory import select_item

    picks = sorted(_picks(client.transport.dispatch("get_inventory", {})), reverse=True)
    if gold:
        # Preserve a separate ascent tool while a gold-capable pick is usable.
        for uses, item, slot in picks:
            if (uses > PICKAXE_RETURN_RESERVE and item in IRON_TIER_PICKAXES and item in pickaxes
                    and any(s != slot and n >= SPARE_USES for n, _, s in picks)):
                return select_item(client, item, slot=slot, allow_swap=True)
        raise MineAbort("gold working pickaxe reserve")
    if prefer_stone:
        # Keep the stronger pick for harder blocks. Both floors still apply.
        picks.sort(key=lambda pick: pick[1] != "minecraft:stone_pickaxe")
    for uses, item, slot in picks:
        if item not in pickaxes or uses <= PICKAXE_RETURN_RESERVE:
            continue
        if uses > SPARE_USES or any(s != slot and n >= SPARE_USES for n, _, s in picks):
            return select_item(client, item, slot=slot, allow_swap=True)
    raise MineAbort("escape pickaxe reserve")


def equip_work_pick(client, pickaxes, reserve, gold, prefer_stone=False):
    from .resources import equip_best_pickaxe
    from ..inventory_evidence import unwrap_inventory, valid_inventory

    equipped = (_select_working(client, pickaxes, gold, prefer_stone) if reserve
                else equip_best_pickaxe(client, pickaxe_ids=sorted(pickaxes)))
    if not equipped:
        raise MineAbort("no pickaxe")
    try:
        raw = client.transport.dispatch("get_inventory", {})
    except Exception as exc:
        raise MineAbort("pickaxe durability unverified") from exc
    data = unwrap_inventory(raw)
    if (not valid_inventory(raw) or not isinstance(data, dict) or raw.get("success") is False
            or data.get("success") is False or data.get("snapshot_valid") is not True
            or not isinstance(data.get("inventory"), list)):
        raise MineAbort("pickaxe durability unverified")
    selected = data.get("selected_slot")
    rows = data.get("inventory", [])
    matches = [r for r in rows if type(r.get("slot")) is int and r["slot"] == selected] if type(selected) is int and 0 <= selected < 9 else []
    held = matches[0] if len(matches) == 1 else {}
    maximum, damage = held.get("max_damage"), held.get("damage")
    if (held.get("id") not in pickaxes or held.get("count", 0) <= 0
            or type(maximum) is not int or type(damage) is not int or not 0 <= damage < maximum):
        raise MineAbort("pickaxe durability unverified")
    if maximum - damage <= PICKAXE_RETURN_RESERVE:
        raise MineAbort("pickaxe return reserve")
    if reserve:
        check_after_use(raw, selected)
