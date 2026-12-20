"""Merchant policy for a pearl shortage. Only pay observed, single-input prices."""

from dataclasses import dataclass

from .wheat_recovery import reserve_count

MC = "minecraft:"
PEARL = MC + "ender_pearl"
GEM = MC + "emerald"
FLESH = MC + "rotten_flesh"
CARROT = MC + "carrot"
BEET = MC + "beetroot"
# Caps, not recipes. Discounts are welcome. Decline demand surcharges.
BUYS = {"farmer": {CARROT: 22, BEET: 15, MC + "potato": 26, MC + "wheat": 20},
        "cleric": {FLESH: 32},
        "fletcher": {MC + "stick": 32}}
KEEP = {CARROT: 54, BEET: 1, MC + "potato": 16, MC + "wheat": 24, MC + "stick": 16}
LEVEL_GOODS = {1: (MC + "redstone", 1), 2: (MC + "lapis_lazuli", 1), 3: (MC + "glowstone", 4)}
LEVEL_XP = {1: 10, 2: 70, 3: 150}
MAX_PRICE = 5
MAX_TRADES = 16


@dataclass(frozen=True)
class Order:
    purpose: str
    payment: str
    price: int
    result: str
    quantity: int
    offer: dict


def natural(n):
    return type(n) is int and n >= 0


def offers(screen):
    """A locked pearl trade is still knowledge of a supplier."""
    rows = screen.get("merchant_offers")
    m = screen.get("merchant", {})
    if (screen.get("type") != "MerchantMenu" or not natural(screen.get("sync_id"))
            or not screen["sync_id"] or screen.get("cursor_empty") is not True
            or not isinstance(rows, list) or not 1 <= len(rows) <= 16
            or not natural(m.get("trader_level")) or not 1 <= m["trader_level"] <= 5
            or not natural(m.get("trader_xp"))):
        raise ValueError("unverified_merchant")
    for i, row in enumerate(rows):
        if (not natural(row.get("index")) or row["index"] != i
                or not natural(row.get("uses")) or not natural(row.get("max_uses"))
                or not row["max_uses"] or not natural(row.get("xp"))
                or type(row.get("available")) is not bool or row.get("out_of_stock") is not (not row["available"])
                or row["available"] != (row["uses"] < row["max_uses"])):
            raise ValueError("unverified_stock")
        for key in ("cost_a", "cost_b", "result"):
            stack = row[key]
            if (not isinstance(stack.get("id"), str) or not stack["id"].startswith(MC)
                    or not natural(stack.get("count")) or stack["count"] > 64
                    or (stack["id"] == MC + "air") != (stack["count"] == 0)
                    or (key != "cost_b" and not stack["count"])):
                raise ValueError("unverified_stack")
    return rows


def describe(screen, profession):
    rows = offers(screen)
    return dict(level=screen["merchant"]["trader_level"], xp=screen["merchant"]["trader_xp"],
                buys=[r["cost_a"]["id"] for r in rows if r["result"]["id"] == GEM
                      and r["cost_a"]["id"] in BUYS.get(profession, {}) and not r["cost_b"]["count"]],
                sells_pearls=profession == "cleric" and screen["merchant"]["trader_level"] >= 4 and any(
                    r["result"]["id"] == PEARL and r["result"]["count"] == 1
                    and r["cost_a"]["id"] == GEM and r["cost_a"]["count"] <= MAX_PRICE
                    and not r["cost_b"]["count"] for r in rows))


def choose(screen, profession, pack, target, *, spent=0, supplier_known=False):
    rows = offers(screen)
    level = screen["merchant"]["trader_level"]
    if not natural(target) or pack[PEARL] >= target or reserve_count(pack) < 32:
        return None
    choices = []
    for row in rows:
        payment, price = row["cost_a"]["id"], row["cost_a"]["count"]
        result, quantity = row["result"]["id"], row["result"]["count"]
        if (not row["available"] or row["cost_b"]["count"] or pack[payment] < price
                or pack[payment] - price < KEEP.get(payment, 0)):
            continue
        if payment in BUYS.get(profession, {}) and price <= BUYS[profession][payment]:
            if result != GEM or quantity != 1 or pack[GEM] >= 64:
                continue
            remaining = pack.copy()
            remaining[payment] -= price
            if reserve_count(remaining) < 32:
                continue
            purpose, rank = "earn", 1
        elif profession == "cleric" and payment == GEM and result == PEARL:
            if level < 4 or price > MAX_PRICE or quantity != 1:
                continue
            purpose, rank = "pearl", 0
        elif (profession == "cleric" and payment == GEM and level in LEVEL_GOODS
              and not supplier_known and row["xp"] > 0 and spent + price <= 12
              and screen["merchant"]["trader_xp"] < LEVEL_XP[level]):
            item, cap = LEVEL_GOODS[level]
            if result != item or price > cap:
                continue
            purpose, rank = "level", 2
        else:
            continue
        choices.append((rank, row["index"], Order(purpose, payment, price, result, quantity, row)))
    return min(choices)[2] if choices else None
