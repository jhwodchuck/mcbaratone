"""Keep a fuel reserve at home from the grove, not from coal ore.

The furnace bank, torches and cooking all burn coal, and coal only comes
from mining trips. The home grove (``home_grove``) already plants saplings
around home and the charcoal harvester (``charcoal_wood``) replants every
trunk it fells, but both only ran when a torch was short. This job runs
the loop on its own: while coal and charcoal at home and in the pack are
below ``FUEL_TARGET``, top the grove up, fell up to ``TRUNKS`` grown trees
and leave their logs in the furnace bank to become charcoal. One coal
burns eight logs into eight charcoal, and charcoal then fuels itself.
"""

from __future__ import annotations

import time
from typing import Any, Optional, Tuple

from . import blueprint, furnace_bank

KEY = "charcoal_supply"
FUELS = furnace_bank.FUELS
#: Coal and charcoal, carried and stored, the job keeps at home.
FUEL_TARGET = 64
TRUNKS = 3
LOGS_PER_TRUNK = 6
SCORE = 105
CHECK_SECONDS = 2 * 3600.0
#: After a pass that felled nothing, the grove needs time to grow.
EMPTY_RETRY_SECONDS = 6 * 3600.0


def _log_kinds() -> Tuple[str, ...]:
    from ..common.resources import LOG_TO_PLANKS

    return tuple(LOG_TO_PLANKS)


def charcoal_smelts() -> Tuple[Tuple[str, str], ...]:
    return tuple((log, "minecraft:charcoal") for log in _log_kinds())


def fuel_stock(client: Any, state: Any) -> int:
    """Coal and charcoal carried and in home storage."""
    return sum(furnace_bank._count(client, item) + furnace_bank._stored(state, item) for item in FUELS)


def _carried_logs(client: Any) -> int:
    return sum(furnace_bank._count(client, log) for log in _log_kinds())


def run_charcoal_supply(client: Any, state: Any, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """Plant, fell a few grown trunks, and load the logs into the bank."""
    from ..common.food_supply import _base_anchor
    from .charcoal_wood import gather_charcoal_logs
    from .home_grove import plant_home_grove

    current = time.time() if now is None else float(now)
    record = blueprint.record_of(state, KEY)
    anchor = _base_anchor(state)
    if anchor is None or not furnace_bank.built(state):
        record["next_check"] = current + CHECK_SECONDS
        return False, "charcoal: no home or no furnace bank", 0, 0
    before = fuel_stock(client, state)
    planted = plant_home_grove(client, state, anchor, now=current)
    felled = 0
    for _ in range(TRUNKS):
        gained = gather_charcoal_logs(client, state, LOGS_PER_TRUNK, anchor)
        if gained <= 0:
            break
        felled += gained
    logs = _carried_logs(client)
    loaded = 0
    if logs:
        _ok, _detail, _b, loaded = furnace_bank.tend_bank(client, state, now=current, extra=charcoal_smelts())
    record.update(last_run=current, felled=felled, planted=planted,
                  next_check=current + (CHECK_SECONDS if felled or loaded else EMPTY_RETRY_SECONDS))
    detail = (f"charcoal: fuel {before}/{FUEL_TARGET}, planted {planted}, felled {felled} log(s), "
              f"{logs} carried to the bank, bank loaded or collected {loaded}")
    print(f"CHARCOAL SUPPLY: {detail}")
    return felled + planted + loaded > 0, detail, before, before + felled


def select_charcoal_supply(state: Any, signals: Any, cooldown_ready: bool, *, now: Optional[float] = None):
    """Offered every couple of hours while the bank is built and fuel is short."""
    from .local_opportunity import LocalOpportunity, OpportunityKind
    from .house_upkeep import _house_origin

    current = time.time() if now is None else float(now)
    house = _house_origin(state)
    if (not cooldown_ready or house is None or not furnace_bank.built(state)
            or not getattr(signals, "safe_for_local_work", False) or not blueprint.due(state, KEY, now=current)):
        return None
    counter = getattr(signals, "count", None)
    carried = sum(counter(item) for item in FUELS) if callable(counter) else 0
    stored = sum(furnace_bank._stored(state, item) for item in FUELS)
    if carried + stored >= FUEL_TARGET:
        return None
    return LocalOpportunity(OpportunityKind.CHARCOAL_SUPPLY, SCORE,
                            f"fuel {carried + stored}/{FUEL_TARGET}: grow and burn charcoal", location=house)


__all__ = ["FUEL_TARGET", "KEY", "charcoal_smelts", "fuel_stock", "run_charcoal_supply", "select_charcoal_supply"]
