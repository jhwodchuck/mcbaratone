"""Report storage outcomes from existing observations, without any bridge reads."""

from collections import Counter

from ..observability import emit_diagnostic
from .chest_pairs import complete_screen


def _counts(raw):
    screen = complete_screen(raw)
    sync = screen.get("sync_id", raw.get("sync_id"))
    if type(sync) is not int or sync < 0:
        raise ValueError("unknown screen")
    capacity = len(screen["slots"]) - 36
    storage, carried = Counter(), Counter()
    free = 0
    for item in screen["slots"]:
        in_chest = item["slot"] < capacity
        if item["count"]:
            target = storage if in_chest else carried
            target[item["id"]] += item["count"]
        elif in_chest:
            free += 1
    return (sync, capacity), storage, carried, free


def report_transfer(direction, chest, before, after, reported_stacks):
    """A click alone is not a transfer. Require matching changes on both sides."""
    evidence = {}
    try:
        identity, stored, held, free = _counts(before)
        final, new_stored, new_held, remaining = _counts(after)
        if identity != final:
            raise ValueError("screen changed")
        withdrawals = (stored - new_stored, new_held - held)
        deposits = (held - new_held, new_stored - stored)
        if direction == "deposit":
            (source, destination), reverse = deposits, withdrawals
        else:
            (source, destination), reverse = withdrawals, deposits
        evidence.update(capacity=identity[1], free_before=free, free_after=remaining)
        if source != destination or any(reverse):
            outcome = "inconsistent_delta"
        else:
            outcome = "confirmed" if source else "unchanged"
            evidence["items"] = dict(source)
    except (KeyError, TypeError, ValueError, AttributeError):
        outcome = "unverified"
    emit_diagnostic("storage_transfer", direction=direction, chest=chest, outcome=outcome,
               reported_stacks=reported_stacks, **evidence)
