"""Home works: structures built from a blueprint, then tended on a timer.

Each work offers itself through ``select(state, signals, cooldown_ready,
now=...)`` and runs through ``run(client, state)``. The scheduler asks this
module once for all of them, so a new work needs no scheduler change.
Functions are looked up on their module at call time.
"""

from __future__ import annotations

import time
from importlib import import_module
from typing import Any, Callable, List, Optional, Tuple

from . import composting, farm_plot, furnace_bank
from .local_opportunity import LocalOpportunity, OpportunityKind

#: kind -> (module, select function, run function)
WORKS = {
    OpportunityKind.FURNACE_BANK: ("furnace_bank", "select_furnace_bank", "run_furnace_bank"),
    OpportunityKind.FARM_PLOT: ("farm_plot", "select_farm_plot", "run_farm_plot"),
    OpportunityKind.CHARCOAL_SUPPLY: ("charcoal_supply", "select_charcoal_supply", "run_charcoal_supply"),
    OpportunityKind.COMPOSTING: ("composting", "select_composting", "run_composting"),
}
KINDS = frozenset(WORKS)
#: Imported here so every blueprint is registered before any site is chosen.
REGISTERED = (composting, farm_plot, furnace_bank)


def _function(kind: OpportunityKind, index: int) -> Callable[..., Any]:
    module, *names = WORKS[kind]
    return getattr(import_module(f"{__package__}.{module}"), names[index])


def select(state: Any, signals: Any, cooldown_ready: Callable[[OpportunityKind, float], bool],
           now: Optional[float] = None) -> List[LocalOpportunity]:
    """Every home work that wants a pass now."""
    current = time.time() if now is None else float(now)
    picks = [_function(kind, 0)(state, signals, cooldown_ready(kind, current), now=current) for kind in WORKS]
    return [pick for pick in picks if pick is not None]


def run(client: Any, state: Any, opportunity: LocalOpportunity) -> Tuple[bool, str, int, int]:
    return _function(opportunity.kind, 1)(client, state)


__all__ = ["KINDS", "WORKS", "run", "select"]
