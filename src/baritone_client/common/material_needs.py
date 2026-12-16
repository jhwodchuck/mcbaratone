"""Bounded procurement targets for unfinished, currently authorized machines."""

from collections import Counter


def build_costs(state):
    """Upper bounds before subtracting ready components in managed stock.

    Derive demand anew so a disabled or completed machine stops requesting
    supplies even after a checkpoint restore. Never authorize a build here.
    """
    data = getattr(state, "custom_data", None)
    costs = Counter()
    if not isinstance(data, dict):
        return costs
    for name in ("cane_machine", "crafter_machine"):
        config = data.get(name)
        if not isinstance(config, dict) or config.get("enabled") is not True:
            continue
        origin = config.get("origin")
        if not isinstance(origin, (list, tuple)) or len(origin) != 3 or not all(type(n) is int for n in origin):
            continue
        if name == "cane_machine":
            from ..automator.cane_machine import PLAN

            placed = config.get("placed", 0)
            if type(placed) is not int or not 0 <= placed <= len(PLAN):
                continue
            remaining = {item for _, item, _ in PLAN[placed:]}
        else:
            from ..automator.crafter_machine import PARTS, RUNTIME

            record = data.get(RUNTIME, {})
            if not isinstance(record, dict) or record.get("pending"):
                continue
            placed = record.get("placed", [])
            if not isinstance(placed, list) or placed != list(PARTS)[:len(placed)]:
                continue
            remaining = {item.removeprefix("minecraft:") for item in list(PARTS)[len(placed):]}
        # One build per pass. Preserve enough iron for the larger job and
        # collect the combined dust requirement while the tunnel is in view.
        iron = sum(n for part, n in (("hopper", 5), ("piston", 1), ("crafter", 5)) if part in remaining)
        costs["iron"] = max(costs["iron"], iron)
        costs["redstone"] += sum(n for part, n in (
            ("observer", 2), ("piston", 1), ("redstone", 1), ("crafter", 3)
        ) if part in remaining)
    return costs


def iron_goal(state) -> int:
    from ..automator.iron_stockpile import LOW_STOCK

    extra = build_costs(state)["iron"]
    return LOW_STOCK + extra if extra else 0


def supplier(item):
    name = item.removeprefix("minecraft:")
    if name.endswith(("_log", "_stem")):
        return "forestry"
    return {"iron_ingot": "iron_refill", "redstone": "incidental_mining",
            "quartz": "nether", "stone": "smelting",
            "cobblestone": "mining", "sugar_cane": "starter_cane"}.get(name, "external_supply")
