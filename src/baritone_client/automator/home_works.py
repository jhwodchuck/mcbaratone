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

from . import composting, farm_plot, furnace_bank, machine_sites, xp_farm
from .local_opportunity import LocalOpportunity, OpportunityKind

#: kind -> (module, select function, run function)
WORKS = {
    OpportunityKind.FURNACE_BANK: ("furnace_bank", "select_furnace_bank", "run_furnace_bank"),
    OpportunityKind.FARM_PLOT: ("farm_plot", "select_farm_plot", "run_farm_plot"),
    OpportunityKind.CHARCOAL_SUPPLY: ("charcoal_supply", "select_charcoal_supply", "run_charcoal_supply"),
    OpportunityKind.CANE_MACHINE: ("cane_machine", "select", "run"),
    OpportunityKind.CRAFTER_MACHINE: ("crafter_machine", "select", "run"),
    OpportunityKind.IRON_FARM_WORK: ("iron_farm_work", "select", "run"),
    OpportunityKind.XP_FARM: ("xp_farm", "select", "run"),
    OpportunityKind.COMPOSTING: ("composting", "select_composting", "run_composting"),
    OpportunityKind.MACHINE_SITE: ("machine_sites", "select_machine_site", "run_machine_site"),
}
KINDS = frozenset(WORKS)
#: Imported here so every blueprint is registered before any site is chosen.
REGISTERED = (composting, farm_plot, furnace_bank, machine_sites, xp_farm)


def _function(kind: OpportunityKind, index: int) -> Callable[..., Any]:
    module, *names = WORKS[kind]
    return getattr(import_module(f"{__package__}.{module}"), names[index])


def select(state: Any, signals: Any, cooldown_ready: Callable[[OpportunityKind, float], bool],
           now: Optional[float] = None) -> List[LocalOpportunity]:
    """Every home work that wants a pass now."""
    current = time.time() if now is None else float(now)
    from .machine_config import KEYS

    picks = []
    for kind in WORKS:
        ready = cooldown_ready(kind, current)
        if kind.value in KEYS:
            config = (getattr(state, "custom_data", None) or {}).get(kind.value)
            if not isinstance(config, dict) or config.get("enabled") is not True:
                continue
        picks.append(_function(kind, 0)(state, signals, ready, now=current))
    return [pick for pick in picks if pick is not None]


def run(client: Any, state: Any, opportunity: LocalOpportunity) -> Tuple[bool, str, int, int]:
    return _function(opportunity.kind, 1)(client, state)


__all__ = ["KINDS", "WORKS", "run", "select"]
