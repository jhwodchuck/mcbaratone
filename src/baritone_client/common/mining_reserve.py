"""Keep enough pickaxe durability for the return from a managed mine."""

from .tunnel_miner import MINING_PICKAXES, MineAbort, PICKAXE_RETURN_RESERVE


def check_after_use(raw, selected):
    """A dig must leave a pick with a full emergency ascent budget."""
    from ..inventory_evidence import observed_free_slots
    from .escape_kit import SPARE_USES
    from .resources import PICKAXE_MAX_DAMAGE
    from ..inventory_evidence import unwrap_inventory

    if observed_free_slots(raw) is not None:
        for row in unwrap_inventory(raw)["inventory"]:
            item = row["id"]
            if item not in MINING_PICKAXES or row["count"] != 1:
                continue
            maximum, damage = row.get("max_damage"), row.get("damage")
            if (type(maximum) is int and maximum == PICKAXE_MAX_DAMAGE.get(item)
                    and type(damage) is int and 0 <= damage < maximum
                    and maximum - damage - int(row["slot"] == selected) >= SPARE_USES):
                return
    raise MineAbort("escape pickaxe reserve")


def equip_work_pick(client, pickaxes, reserve):
    from .resources import equip_best_pickaxe
    from ..inventory_evidence import unwrap_inventory, valid_inventory

    if not equip_best_pickaxe(client, pickaxe_ids=sorted(pickaxes)):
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
