"""Low-frequency snapshots from existing scheduler inputs only."""
from ..observability import emit_diagnostic
from .machine_config import KEYS

_last = None


def observe(state, signals, clocks, now):
    global _last
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict) or not signals.observed:
        return
    if _last is not None and 0 <= now - _last < 300:
        return
    _last = now
    for kind in (*sorted(KEYS), "farm_plot", "animal_pen", "composting", "furnace_bank", "charcoal_supply"):
        data = custom.get("composter" if kind == "composting" else kind) or {}
        if not isinstance(data, dict):
            continue
        status, action = "awaiting_check", "inspect"
        target = observed = unit = None
        if kind in KEYS and data.get("enabled") is not True:
            status, action = "disabled", "none"
        elif kind == "xp_farm":
            target, observed, unit = data.get("target_level", 33), signals.experience_level, "level"
            if type(observed) is int and observed >= target:
                status, action = "target_met", "none"
        elif kind in ("crafter_machine", "cane_machine"):
            if not data.get("origin"):
                status, action = "needs_site", "machine_site"
            elif kind == "crafter_machine":
                from .crafter_machine import RECIPES, RUNTIME
                record = custom.get(RUNTIME) or {}
                if record.get("pending"):
                    status, action = "unconfirmed", "inspect_grid"
                elif data.get("recipe") in RECIPES:
                    unit, reserve = RECIPES[data["recipe"]]
                    target = max(0, 9 - record.get("queued", 0))
                    observed = max(0, signals.count(unit) - reserve)
                    if observed < target:
                        status, action = "needs_input", "check_managed_storage"
            else:
                from .cane_machine import PLAN
                target, observed, unit = len(PLAN), data.get("placed", 0), "parts"
                if observed < target:
                    status, action = "unfinished", "supply_and_build"
                else:
                    status, action = "assembled", "check_output"
        elif kind == "charcoal_supply":
            from .charcoal_supply import FUEL_TARGET
            target, unit = FUEL_TARGET, "fuel_including_storage"
        elif kind not in KEYS:
            status = "assembled" if data.get("finished") else "unfinished"
            action = "tend" if data.get("finished") else "build"
        check = data.get("next_check")
        due = max(clocks.get(kind, 0), check if type(check) in (int, float) else 0)
        emit_diagnostic("production_status", kind=kind, status=status, target=target, unit=unit,
                        observed=observed, action=action, not_before=due if due > now else None)
