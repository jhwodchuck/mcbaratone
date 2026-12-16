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
RESUME_HEALTH = 16.0  # the ENGAGE floor: do not walk back toward a fight below it
RESUME_ATTEMPTS = 3
SETTLE_SECONDS = 15.0
ALERT_CALM_TICKS = 4  # 2 s of a threat in view that neither closes nor attacks
# Interventions that are not a fight: re-walking the same route after an
# aquatic escape can lead back into the same water (riverbed drownings).
_NOT_A_FIGHT = {"aquatic", "incomplete_snapshot"}


def idle_hysteresis(client, decision) -> bool:
    """True when a RECOVER decision is only the post-fight timer, and fed.

    Unreadable state keeps the old stationary recovery.
    """
    if decision.primary is not None or decision.reason != HYSTERESIS_REASON:
        return False
    try:
        state = client.transport.dispatch("get_state", {})
        health = float(state["health"])
        # get_state reports "food_level"; tick and telemetry payloads say "food".
        food = float(state.get("food_level", state.get("food")))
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
    intervention = getattr(client, "_last_defense_intervention", None)
    if intervention in _NOT_A_FIGHT:
        return None
    return str(intervention or "defense")


def _settle(client, until: float) -> bool:
    """Let defence finish. True once defence is quiet and health allows a fight.

    A False defence tick is not enough: ALERT (a threat in view, not closing)
    also returns False. CLEAR is accepted at once, ALERT only after it holds.
    A fed player below 16 hp waits here for regeneration until ``until``.
    """
    from .combat import _defense_runtime, ensure_alive
    from .defense import DefenseMode
    from .navigation import run_navigation_defense
    from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    calm_ticks = 0
    try:
        while True:
            state = client.transport.dispatch("get_state", {})
            ensure_alive(client, state)
            health = float(state.get("health", 0) or 0)
            food = float(state.get("food_level", state.get("food")) or 0)
            if health < HEALTHY or (health < RESUME_HEALTH and food < FED):
                return False  # too hurt, or no regeneration to wait for
            quiet = run_navigation_defense(client) is False
            mode = _defense_runtime(client).mode
            # A walk tolerates ALERT (a threat in view, not closing); accept it
            # only once it has held still for several ticks.
            calm_ticks = calm_ticks + 1 if quiet and mode is DefenseMode.ALERT else 0
            if health >= RESUME_HEALTH and quiet and (
                    mode is DefenseMode.CLEAR or calm_ticks >= ALERT_CALM_TICKS):
                return True
            if time.monotonic() >= until:
                return False
            time.sleep(0.5)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False  # an unreadable settle ends the walk as the old code did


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
    if hard_deadline is None:  # walking plus every settle, never unbounded
        hard_deadline = time.monotonic() + remaining + (attempts - 1) * SETTLE_SECONDS
    for attempt in range(1, max(1, attempts) + 1):
        remaining = min(remaining, hard_deadline - time.monotonic())
        if attempt > 1 and remaining < 1:
            emit_diagnostic("walk_abandoned", label=label, attempts=attempt - 1, reason="deadline")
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
        until = min(time.monotonic() + SETTLE_SECONDS, hard_deadline)
        if not _settle(client, until):
            emit_diagnostic("walk_abandoned", label=label, attempts=attempt,
                            cancel_source=source, reason="defence did not settle")
            return False
        print(f"NAVIGATION: defence ({source}) interrupted the {label}; resuming "
              f"(attempt {attempt + 1}/{attempts}, {max(0.0, remaining):.0f}s walking left)")
        emit_diagnostic("walk_resumed", label=label, attempt=attempt + 1,
                        cancel_source=source, remaining_s=round(max(0.0, remaining), 1))
    return False
