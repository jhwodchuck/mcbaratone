"""Stop a blocked bot from camping in place forever.

A scheduling hold is meant to be temporary: wait out the night, let health
regenerate, let a creeper wander off. Nothing bounded it, so a bot whose
blocker never clears holds forever. Bot18 -- the fleet's food worker -- stood
healthy and well fed inside a nest of 26 hostiles for hours, unable to satisfy
``nearby_hostiles == 0`` and unable to conclude that the spot was the problem.
The fleet starved while its food worker waited politely.

Two facts made it invisible. ``escalation_level`` was computed and never read
by anything, and ``record_productive_attempt`` only fires when an attempt
actually runs -- so a bot that holds never increments a no-progress streak at
all. Camping was not merely tolerated, it was unmeasured.

Automatic relocation is for workers without an established home. A blocked
job or a persistent hold alone cannot establish that leaving supplies and
shelter behind is safer. Explicit site moves and survival recovery remain
independent of these two scheduler triggers.

Movement runs as recovery navigation on purpose. The critical-health travel
gate refuses long routes below the regeneration floor, and a starving camped
bot is exactly who needs to move; gating the escape on the condition the
escape relieves is the deadlock this module exists to break.
"""

from __future__ import annotations

import time
from math import hypot, isfinite
from typing import Any, Mapping, Tuple

from .. import observability

#: Consecutive holds tolerated before the bot must move. At roughly one
#: scheduling tick per 30s this is a few minutes of genuine waiting, which
#: covers a night cycle or a wandering mob without tolerating a camp.
CAMP_HOLD_LIMIT = 12
#: How far to relocate. Far enough to leave a mob-dense pocket and reach
#: different terrain, short enough to stay bounded and interruptible.
CAMP_BREAK_DISTANCE = 96
#: Headings rotate so a bot that must break camp repeatedly fans out instead
#: of retreading one corridor.
_HEADINGS: Tuple[Tuple[int, int], ...] = (
    (1, 0), (0, 1), (-1, 0), (0, -1),
    (1, 1), (-1, -1), (1, -1), (-1, 1),
)
_LEDGER = "camp_holds"
#: Long enough to swim from a lake's middle to its loaded shore while the
#: player still breathes at the surface; the drowning reflex is the fallback.
SHORE_SWIM_TIMEOUT = 30.0


def _ledger(state: Any) -> dict:
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        custom = {}
        state.custom_data = custom
    ledger = custom.setdefault(_LEDGER, {})
    if not isinstance(ledger, dict):
        ledger = {}
        custom[_LEDGER] = ledger
    return ledger


def record_hold(state: Any, reason: str, *, now: float | None = None) -> int:
    """Count one decision to do nothing. Returns the consecutive streak."""
    ledger = _ledger(state)
    timestamp = time.time() if now is None else float(now)
    previous = str(ledger.get("reason", ""))
    streak = int(ledger.get("streak", 0) or 0)
    # A changed blocker means the situation is still moving; only an
    # unchanging reason indicates a genuine camp.
    ledger["streak"] = streak + 1 if reason == previous else 1
    ledger["reason"] = str(reason)
    ledger["last_hold_at"] = timestamp
    return int(ledger["streak"])


def clear_holds(state: Any) -> None:
    """Any real work proves the bot is not camped."""
    ledger = _ledger(state)
    ledger["streak"] = 0
    ledger["reason"] = ""


def hold_streak(state: Any) -> int:
    try:
        return int(_ledger(state).get("streak", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _has_home(state: Any) -> bool:
    """Use a saved anchor only to veto speculative travel, never to route."""
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, Mapping):
        return False
    structures = custom.get("structures")
    house = structures.get("starter_house") if isinstance(structures, Mapping) else None
    origin = house.get("origin") if isinstance(house, Mapping) else None
    for anchor in (custom.get("base_location"), origin):
        if isinstance(anchor, (list, tuple)) and len(anchor) == 3:
            try:
                if all(not isinstance(v, bool) and isfinite(float(v)) for v in anchor):
                    return True
            except (TypeError, ValueError, OverflowError):
                continue
    return False


def should_break_camp(state: Any, *, limit: int = CAMP_HOLD_LIMIT) -> bool:
    """Repeated holds justify speculative relocation only without a home."""
    return hold_streak(state) >= max(1, int(limit)) and not _has_home(state)


def next_heading(state: Any) -> Tuple[int, int]:
    """Return the next relocation heading, rotating across attempts."""
    ledger = _ledger(state)
    index = int(ledger.get("heading_index", 0) or 0)
    ledger["heading_index"] = (index + 1) % len(_HEADINGS)
    return _HEADINGS[index % len(_HEADINGS)]


def _unfenced_target(client: Any, state: Any, x: int, z: int, distance: int):
    """The next heading whose column lies outside every recorded drowning fence.

    Headings rotate around wherever the bot stands, so from one home the same
    eight columns recur, and a column in a lake drowns the bot again and again.
    """
    from ..common.water_hazards import bind_drowning_hazards, fenced_hazard

    bind_drowning_hazards(client, state)
    for _ in _HEADINGS:
        dx, dz = next_heading(state)
        target = (x + dx * distance, z + dz * distance)
        hazard = fenced_hazard(client, *target)
        if hazard is None:
            return target
        print(
            f"  BREAK CAMP: column {target} is inside the fence around "
            f"drowning spot {hazard}; trying the next heading"
        )
    return None


def _swim_ashore(client: Any, state: Any) -> None:
    """Never leave a relocation afloat.

    A column goal is satisfied on a lake's surface. The route then stops, and
    with nothing swimming the player sinks. Live A1 2026-11-09..12-01: 65 of
    165 deaths came within 12 blocks of a relocation column, mostly on lake beds.
    """
    from ..common.aquatic_survival import player_is_in_water
    from ..common.combat import ensure_alive
    from ..common.surface_recovery import reach_breathing_air
    from ..common.tasks import PlayerDeathDetected

    if not isinstance(state, Mapping) or state.get("is_dead"):
        return
    if not player_is_in_water(client, state):
        return
    print("  BREAK CAMP: relocation ended in water; swimming to dry land")
    try:
        if not reach_breathing_air(
            client, timeout=SHORE_SWIM_TIMEOUT, ensure_alive=ensure_alive,
            require_stable_support=True,
        ):
            print("  BREAK CAMP: no dry land reached; the drowning reflex takes over")
    except PlayerDeathDetected:
        raise
    except Exception as exc:
        print(f"  BREAK CAMP: swim to dry land failed ({exc})")


def break_camp(
    client: Any,
    state: Any,
    *,
    distance: int = CAMP_BREAK_DISTANCE,
    goto: Any = None,
    trigger: str = "explicit",
    detail: str = "",
) -> bool:
    """Relocate away from a spot the bot has proven it cannot work in.

    Returns True when the bot actually moved. Failure is not fatal: the streak
    persists, a different heading is tried next time, and the caller may
    escalate further.

    The goal is a column, so Baritone picks the ground height. An exact goal
    at the bot's own Y is a point in the air whenever the land falls away:
    live A1, on a y=107 hilltop, was sent to (-365,107,85) over y=93 trees.
    Baritone pillared 13 blocks up to reach it, then bridged 33 blocks toward
    the next target until the cobblestone ran out, stranding the bot.

    A column can also be a lake, and the route counts its surface as arrival.
    So the route avoids water (an unreachable lake column ends the trip on its
    shore), columns fenced by earlier drownings are skipped, and a trip that
    still ends afloat swims to dry land before returning.
    """
    from ..common.navigation import allow_recovery_navigation
    from ..common.navigation import goto_xz as default_goto
    from ..common.water_hazards import avoiding_water

    travel = default_goto if goto is None else goto
    try:
        snapshot = client.transport.dispatch("get_state", {})
    except Exception:
        return False
    position = snapshot.get("block_position", snapshot.get("position", {})) or {}
    try:
        x = int(position["x"])
        z = int(position["z"])
    except (KeyError, TypeError, ValueError):
        return False

    target = _unfenced_target(client, state, x, z, int(distance))
    if target is None:
        print("  BREAK CAMP: every heading ends at a known drowning spot; staying put")
        return False
    observability.emit_event(
        "camp_relocation", trigger=trigger, detail=detail[:160], decision="started",
        origin_column=(x, z), target_column=target,
    )
    print(
        f"  BREAK CAMP: {detail or trigger}; "
        f"relocating {distance} blocks to column {target}"
    )

    # Recovery-marked: the travel gate must not refuse the escape from the
    # very condition that triggers the gate.
    @allow_recovery_navigation
    @avoiding_water
    def _travel(_client: Any) -> bool:
        return bool(travel(_client, target[0], target[1], timeout=120))

    try:
        moved = _travel(client)
    except Exception as exc:  # a failed relocation must not kill the caller
        print(f"  BREAK CAMP failed: {exc}")
        moved = None
    try:
        after = client.transport.dispatch("get_state", {})
    except Exception:
        after = None
    # Water routes are restored by now, so the swim may use them.
    _swim_ashore(client, after)
    if moved is None:
        return False
    if not moved and isinstance(after, Mapping):
        # Baritone can report a failed route after doing the useful part of
        # the work (live Bot18: traversed the full 96-block relocation, then
        # immediately relocated again because the stale streak remained 13).
        # Measure the postcondition before classifying the recovery as failed.
        try:
            after_position = after.get(
                "block_position", after.get("position", {})
            ) or {}
            displacement = hypot(
                float(after_position["x"]) - x,
                float(after_position["z"]) - z,
            )
            if displacement >= min(12.0, max(3.0, float(distance) / 4.0)):
                print(
                    "  BREAK CAMP: verified "
                    f"{displacement:.0f}-block relocation despite route result"
                )
                moved = True
        except (KeyError, TypeError, ValueError):
            pass
    if moved:
        clear_holds(state)
    return bool(moved)


def note_hold(client: Any, state: Any, reason: str) -> bool:
    """Record one hold and break camp if the bot has held too many times."""
    streak = record_hold(state, reason)
    if not should_break_camp(state):
        if streak == CAMP_HOLD_LIMIT:
            observability.emit_event(
                "camp_relocation", trigger="hold", decision="suppressed",
                reason="established_home", blocker=reason[:160], hold_streak=streak,
            )
        return False
    return break_camp(client, state, trigger="hold", detail=f"held {streak}x on '{reason}'")


#: mutual_aid.py raises a fleet-aid request at this same threshold; a solo
#: bot has no fleet to answer it, so this is the self-rescue fallback.
ESCALATION_SELF_RESCUE_THRESHOLD = 3
#: Escalation outlives any single attempt, so without spacing every failed
#: attempt relocated again: live A1 broke camp 1,870 times in under six
#: days, and 52 of its 67 deaths came within two minutes of a relocation.
ESCALATION_SELF_RESCUE_COOLDOWN = 1800.0


def self_rescue_if_escalated(
    client: Any,
    state: Any,
    attempt: Any,
    *,
    goto: Any = None,
    now: float | None = None,
) -> bool:
    """Break camp once work_progress reports sustained no-progress escalation.

    Repeated defensive work can monopolize the scheduler without changing
    the environment. A solo worker needs a bounded local fallback when
    repeated no-progress attempts would otherwise request fleet assistance.
    """
    level = int(getattr(attempt, "escalation_level", 0) or 0)
    if level < ESCALATION_SELF_RESCUE_THRESHOLD:
        return False
    ledger = _ledger(state)
    work = state.custom_data.get("productive_work")
    kind = str(work.get("last_kind", "unknown"))[:80] if isinstance(work, Mapping) else "unknown"
    if _has_home(state):
        observability.emit_event(
            "camp_relocation", trigger="escalation", decision="suppressed",
            reason="established_home", job_kind=kind, escalation_level=level,
            no_progress_streak=getattr(attempt, "no_progress_streak", None),
        )
        return False
    timestamp = time.time() if now is None else float(now)
    try:
        elapsed = timestamp - float(ledger["last_self_rescue_at"])
    except (KeyError, TypeError, ValueError):
        elapsed = ESCALATION_SELF_RESCUE_COOLDOWN
    if 0 <= elapsed < ESCALATION_SELF_RESCUE_COOLDOWN:
        return False
    # Stamped before moving: a relocation that fails is spaced out as well.
    ledger["last_self_rescue_at"] = timestamp
    try:
        return break_camp(
            client, state, goto=goto, trigger="escalation", detail=f"{kind} escalation {level}",
        )
    except Exception as exc:  # best-effort; never kill the scheduler
        print(f"  Escalation self-rescue failed: {exc}")
        return False


__all__ = [
    "note_hold",
    "self_rescue_if_escalated",
    "CAMP_HOLD_LIMIT",
    "CAMP_BREAK_DISTANCE",
    "ESCALATION_SELF_RESCUE_COOLDOWN",
    "ESCALATION_SELF_RESCUE_THRESHOLD",
    "break_camp",
    "clear_holds",
    "hold_streak",
    "next_heading",
    "record_hold",
    "should_break_camp",
]
