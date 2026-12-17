"""Pace repeated verifier misses across objective rearming and checkpoint reloads."""

from dataclasses import replace
from hashlib import sha256
from math import ceil
import time

from ..observability import emit_diagnostic


KEY = "phase_verification_failures"
MAX_WAIT = 300


def _records(state):
    custom = getattr(state, "custom_data", None)
    records = custom.get(KEY) if isinstance(custom, dict) else None
    return records if isinstance(records, dict) else {}


def clear(state, phase, reason):
    if _records(state).pop(phase.name, None) is not None:
        emit_diagnostic("phase_verification_reset", phase=phase.name, reason=reason)


def record(state, phase, verification):
    """Return True when another inline retry would repeat the same failed check."""
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        return False
    if verification.success:
        clear(state, phase, "verified")
        return False
    records = custom[KEY] = _records(state)
    gates = tuple(verification.gate_ids)
    reason = str(verification.reason)
    signature = sha256(repr((gates, reason)).encode()).hexdigest()
    previous = records.get(phase.name)
    repeats = 1
    if isinstance(previous, dict) and previous.get("signature") == signature:
        count = previous.get("repeats")
        if type(count) is int and count > 0:
            repeats += min(999999, count)
    delay = min(MAX_WAIT, 30 * 2 ** min(4, repeats - 2)) if repeats > 1 else 0
    records[phase.name] = dict(signature=signature, repeats=repeats, reason=reason[:240],
                               retry_at=time.time() + delay)
    emit_diagnostic("phase_verification_failure", phase=phase.name, gates=list(gates),
                    delay_s=delay, **records[phase.name])
    return bool(delay)


def pace(state, objective, signals, plan):
    """Use existing recovery work while waiting. Never delay returning from another dimension."""
    if (objective is None or plan.hold or not signals.observed
            or signals.dimension not in ("overworld", "minecraft:overworld")):
        return plan
    record = _records(state).get(objective.phase.name)
    retry_at = record.get("retry_at") if isinstance(record, dict) else None
    now = time.time()
    if type(retry_at) not in (float, int) or not now < retry_at <= now + MAX_WAIT:
        return plan
    hold = (f"{objective.phase.name} verification retry in {ceil(retry_at - now)}s "
            f"after {record.get('repeats')} identical failures: {record.get('reason')}")
    return replace(plan, step="rearm", hold=hold, allowed=frozenset())
