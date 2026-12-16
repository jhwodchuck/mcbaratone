"""Keep defence from ending walks it has no reason to end.

Live A1 2026-12-15: 5 of 9 gold trips ended at the doorstep with 0 ore. Each
had one walk (the mine-entrance approach or the tunnel rejoin) and the first
defence tick after a fight cancelled it. At 21:30 the rejoin was cancelled at
health 20 and food 20 by "Recovery mode (recovery hysteresis)": the post-fight
hold sent ``#stop`` with no threat in sight and nothing to eat or heal, then
the trip gave up after 14 s of its 90 s budget.

Two rules live here:

* An idle post-fight hold (no threat, food >= 18, health >= 12) has nothing to
  recover, so it must not stop the walk. Below those levels the old stationary
  eat/regen recovery still runs.
* A walk that defence did end is not evidence the target is unreachable. Let
  defence settle, then walk again, a bounded number of times.
"""

from __future__ import annotations

import time
from typing import Callable, Optional

from ..observability import emit_diagnostic

HYSTERESIS_REASON = "recovery hysteresis"
FED = 18  # Minecraft regeneration needs food >= 18.
HEALTHY = 12.0  # Below this defend_or_flee already returns "critical health".
RESUME_ATTEMPTS = 3
SETTLE_SECONDS = 15.0


def idle_hysteresis(client, decision) -> bool:
    """True when a RECOVER decision is only the post-fight timer, and fed.

    Unreadable state keeps the old stationary recovery.
    """
    if decision.primary is not None or decision.reason != HYSTERESIS_REASON:
        return False
    try:
        state = client.transport.dispatch("get_state", {})
        health = float(state["health"])
        food = float(state["food"])
    except Exception:
        return False
    if health < HEALTHY or food < FED:
        return False
    client._last_defense_intervention = "idle_recovery_hysteresis"
    return True


def _interrupted_by_defence(client) -> Optional[str]:
    """Return the cancel source if the last walk ended in a defence abort."""
    if getattr(client, "_last_navigation_survival_abort", False):
        return None
    outcome = getattr(client, "_last_navigation_outcome", None)
    evidence = getattr(client, "_last_navigation_evidence", None) or {}
    if outcome == "unknown":
        outcome = evidence.get("requested_outcome")
    if outcome != "defense_abort":
        return None
    return str(getattr(client, "_last_defense_intervention", None) or "defense")


def _settle(client, until: float) -> bool:
    """Let defence finish. True once it is clear and the player is healthy."""
    from .combat import ensure_alive
    from .navigation import run_navigation_defense

    while True:
        state = client.transport.dispatch("get_state", {})
        ensure_alive(client, state)
        if float(state.get("health", 0) or 0) < HEALTHY:
            return False
        if run_navigation_defense(client) is False:
            return True
        if time.monotonic() >= until:
            return False
        time.sleep(0.5)


def walk_resuming(
    client,
    walk: Callable[[int], bool],
    timeout: float,
    *,
    label: str,
    hard_deadline: Optional[float] = None,
    attempts: int = RESUME_ATTEMPTS,
) -> bool:
    """Run ``walk(timeout_s)``; after a defence abort, settle and walk again.

    ``timeout`` is walking time only: the settle wait is not billed to it.
    ``hard_deadline`` (monotonic) still bounds walking and settling together,
    for callers such as the tunnel return that must stop by a fixed time.
    """
    remaining = float(timeout)
    for attempt in range(1, max(1, attempts) + 1):
        if hard_deadline is not None:
            remaining = min(remaining, hard_deadline - time.monotonic())
        if attempt > 1 and remaining < 1:
            return False
        client._last_navigation_outcome = None  # never act on a stale outcome
        started = time.monotonic()
        if walk(max(1, int(remaining))):
            return True
        remaining -= time.monotonic() - started
        source = _interrupted_by_defence(client)
        if source is None or attempt >= attempts:
            if source is not None:
                emit_diagnostic("walk_abandoned", label=label, attempts=attempt, cancel_source=source)
            return False
        until = time.monotonic() + SETTLE_SECONDS
        if hard_deadline is not None:
            until = min(until, hard_deadline)
        if not _settle(client, until):
            emit_diagnostic("walk_abandoned", label=label, attempts=attempt,
                            cancel_source=source, reason="defence did not settle")
            return False
        print(f"NAVIGATION: defence ({source}) interrupted the {label}; resuming "
              f"(attempt {attempt + 1}/{attempts}, {max(0.0, remaining):.0f}s walking left)")
        emit_diagnostic("walk_resumed", label=label, attempt=attempt + 1,
                        cancel_source=source, remaining_s=round(max(0.0, remaining), 1))
    return False
