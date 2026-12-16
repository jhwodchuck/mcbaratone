"""Prepare a gold-capable pick at home independently of mining trip timers."""

from ..common import piglin_ward
from . import iron_stockpile as mine
from .armor_recovery import _home
from .local_opportunity import LocalOpportunity, OpportunityKind

MINING_PREP_SCORE = 190


def _blocker(client, state, stock, gold_gate="", *, ward_priority=False):
    if stock is None:
        return "departure_unverified"
    if stock < (mine.IRON_PICKAXE_MIN_INGOTS if ward_priority else mine.LOW_STOCK):
        return "iron_refill_needed"
    # Reuse the tool check when the gold offer was evaluated this pass.
    # A trip on cooldown has not evaluated its equipment, so check it here.
    if gold_gate in ("iron_pickaxe_unverified", "gold_not_requested"):
        return gold_gate
    if gold_gate not in ("missing_carried_stick_materials", "insufficient_carried_iron"):
        ready = mine._gold_pickaxe_ready(client)
        if ready is None:
            return "iron_pickaxe_unverified"
        if ready:
            if not ward_priority or stock >= mine.LOW_STOCK or mine._gold_pickaxe_ready(client, reserve=True):
                return "iron_pickaxe_ready"
        elif ward_priority and stock < mine.IRON_PICKAXE_MIN_INGOTS + 3:
            return "iron_refill_needed"
    if not piglin_ward.gold_wanted(client, state):
        return "gold_not_requested"
    return ""


def select_mining_prep(client, state, signals, current, cooldown_ready, trace=None, *, ward_priority=False):
    """A stone pick can pass routine kit checks while the pack lacks stick wood.

    Reuse the mining safety snapshot when available. A missing ingredient
    in the pack should not prevent visiting storage to look for it.
    """
    from .mining_gates import departure_stock

    kind = OpportunityKind.MINING_PREP
    if not cooldown_ready(kind, current):
        reason = "cooldown"
    elif _home(state) is None:
        reason = "home_unknown"
    elif not signals.safe_for_local_work:
        reason = "unsafe_local_work"
    elif trace is not None:
        stock, reason = trace.mining_stock, trace.mining_blocker
        if reason == "missing_usable_pickaxe":
            stock, reason = departure_stock(client, state, signals, require_pickaxe=False)
        reason = reason or _blocker(client, state, stock, trace.mining_reasons.get("gold_trip"),
                                    ward_priority=ward_priority)
    else:
        stock, reason = departure_stock(client, state, signals, require_pickaxe=False)
        reason = reason or _blocker(client, state, stock, ward_priority=ward_priority)
    if reason:
        if trace is not None:
            trace.mining_reasons[kind.value] = reason
        return None
    return LocalOpportunity(kind, MINING_PREP_SCORE, "prepare an iron pickaxe and reserve for gold mining",
                            target_item=mine.IRON_PICKAXE, ward_priority=ward_priority)


def run_mining_prep(client, state, *, ward_priority=False):
    """Recheck before travel and again at home. Never start a trip here."""
    from .mining_gates import departure_stock

    anchor = _home(state)
    if anchor is None:
        return False, "mining prep: home unknown", 0, 0
    stock, reason = departure_stock(client, state, None, require_pickaxe=False)
    if blocker := reason or _blocker(client, state, stock, ward_priority=ward_priority):
        return False, f"mining prep: {blocker}", 0, 0
    if not mine._near(client, anchor, mine.HOME_RANGE):
        if not mine._walk_home(client, anchor) or not mine._near(client, anchor, mine.HOME_RANGE):
            return False, "mining prep: could not reach home", 0, 0
        stock, reason = departure_stock(client, state, None, require_pickaxe=False)
        if blocker := reason or _blocker(client, state, stock, ward_priority=ward_priority):
            return False, f"mining prep at home: {blocker}", 0, 0
    detail = mine._ensure_iron_pickaxe(client, state)
    if mine._gold_pickaxe_ready(client) is True:
        if ward_priority and stock < mine.LOW_STOCK:
            if not mine._gold_pickaxe_ready(client, reserve=True):
                mine._stock_pickaxe_materials(client, state)
            if mine._gold_pickaxe_ready(client, reserve=True) is not True:
                return False, "mining prep: replacement iron reserve unverified", 0, 0
        return True, detail or "verified usable iron-tier pickaxe", 0, 1
    if mine._count(client, mine.IRON_INGOT) < mine.IRON_PICKAXE_MIN_INGOTS:
        return False, "mining prep: insufficient ingots after home restock", 0, 0
    if not mine._has_stick_wood(client):
        return False, "mining prep: missing stick materials after home restock", 0, 0
    return False, "mining prep: usable iron-tier pickaxe not verified after crafting", 0, 0
