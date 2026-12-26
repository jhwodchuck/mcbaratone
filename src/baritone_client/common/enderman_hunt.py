"""Bounded Enderman scouting, shelter preparation and pearl collection."""

import logging
import math
import time
from types import SimpleNamespace

from . import defence_walks, pearl_combat, pearl_recovery, pearl_shelter, pearl_sites
from .combat import defend_or_flee, eat_until_hunger, ensure_alive, heal_if_needed
from .inventory import count_item, get_equipped_armor
from .navigation import goto as _supervised_goto
from .nether import _world_difficulty
from .pearl_telemetry import Hunt
from .pearl_rotation import note_watch, rested_sites
from .tasks import (PlayerDeathDetected, SurvivalRecoveryRequired, ProgressRecoveryRequired,
                    IncrementalProgressRequired, PacingHoldRequired)

PEARL = "minecraft:ender_pearl"
logger = logging.getLogger(__name__)

_ENDERMAN_MIN_ARMOR_PIECES = 3
_ENDERMAN_MIN_HEALTH = 12.0
# Natural regeneration stops entirely below 18 food, so a hunt started under it
# cannot heal from the fight it is about to start.
_ENDERMAN_MIN_FOOD = 18
# A damaged roof or regrowing plants must not buy unlimited free retries.
_MAX_BUILD_HOLDS = 3
# One full 11,000-tick hunting window at 20 TPS, even if the world clock stalls.
_MAX_NIGHT_WATCH = 550
# One mob reaching the canopy must not cost the rest of the night, but a site
# that keeps being attacked must still be abandoned.
_MAX_WATCH_RESUMES = 6
_MAX_RESUME_DISTANCE = 32
# Endermen in caves below the canopy never gain line of sight to the watch.
_LEVEL_BAND = 16


def _enderman_safety_tick(client) -> bool:
    """Run one defensive/recovery poll; return False when the hunt must stop.

    ``defend_or_flee`` is the canonical handler for the skeletons and creepers
    that actually kill a bot standing in a cave, and it raises
    ``PlayerDeathDetected`` so a dead player can never keep hunting.
    """
    if defend_or_flee(client):
        return False
    heal_if_needed(client, threshold=_ENDERMAN_MIN_HEALTH)
    eat_until_hunger(client, minimum_food=_ENDERMAN_MIN_FOOD)

    state = client.transport.dispatch("get_state", {})
    ensure_alive(client, state)

    armor_pieces = len(get_equipped_armor(client))
    if armor_pieces < _ENDERMAN_MIN_ARMOR_PIECES:
        logger.warning(
            "Pausing Enderman hunt: only %d/4 armor pieces equipped (need %d). "
            "An unarmored bot cannot survive the fight it is about to start.",
            armor_pieces,
            _ENDERMAN_MIN_ARMOR_PIECES,
        )
        return False

    health = float(state.get("health", 0) or 0)
    food = int(state.get("food_level", state.get("food", 0)) or 0)
    if health < _ENDERMAN_MIN_HEALTH or food < _ENDERMAN_MIN_FOOD:
        logger.warning(
            "Pausing Enderman hunt: health %.1f food %d below the %.1f/%d "
            "floor required to survive a provoked Enderman",
            health,
            food,
            _ENDERMAN_MIN_HEALTH,
            _ENDERMAN_MIN_FOOD,
        )
        return False
    return True


def _live(client):
    live = client.transport.dispatch("get_state", {})
    ensure_alive(client, live)
    if (live.get("error") or live.get("success") is False
            or live.get("dimension") != "minecraft:overworld"):
        raise ValueError("not in observed Overworld")
    return live


def _position(live):
    pos = tuple(live["block_position"][k] for k in "xyz")
    if not all(type(v) is int for v in pos):
        raise ValueError("unreadable position")
    return pos


def _travel(client, goal, hunt, deadline):
    if _position(_live(client)) == goal:
        return "arrived"
    attempts = 0

    def approach(timeout):
        nonlocal attempts
        if attempts:
            if pearl_recovery._pending(client) or not _enderman_safety_tick(client):
                return False
            here = _position(_live(client))
            if not pearl_shelter._safe(client, here):
                return False
            hunt.record("resume_approach", position=here, reason="defense settled")
        attempts += 1
        if time.time() >= deadline:
            return False
        with pearl_shelter.movement_guard(client):
            ok = _supervised_goto(client, *goal, timeout=timeout, tolerance=0.7,
                                  route_guard=lambda s: s.get("dimension") == "minecraft:overworld")
        if not ok and client._last_navigation_outcome == "unknown":
            # Other walks may retry on the requested outcome. This hunt must
            # observe the previous goal actually stopped before moving again.
            raise _UnconfirmedStop
        return ok

    try:
        arrived = defence_walks.walk_resuming(
            client, approach, 35, label="pearl shelter approach",
            hard_deadline=time.monotonic() + max(0, deadline - time.time()))
    except _UnconfirmedStop:
        hunt.record("navigation_stop", position=goal, reason="unconfirmed stop")
        return "unsafe"
    live = _live(client)
    if arrived and _position(live) == goal and live.get("is_on_ground") is True:
        hunt.record("arrival", position=goal)
        return "arrived"
    reason = client._last_navigation_outcome or "unverified"
    stalled = reason in ("stalled", "timeout")
    hunt.record("navigation_stall" if stalled else "navigation_stop", position=goal, reason=reason)
    # A grass-covered center may be unreachable until the builder clears it.
    # Survey from within the footprint. prepare() still requires exact center
    # occupancy and a freshly verified roof before allowing any combat.
    here = _position(live)
    if (stalled and here in pearl_shelter._square(goal) and not pearl_recovery._pending(client)
            and pearl_shelter._here(client) == here and pearl_shelter._safe(client, here)):
        hunt.record("nearby_survey", position=here, reason=reason)
        return "nearby"
    return "stalled" if stalled else "unsafe"


class _UnconfirmedStop(Exception):
    """Do not retry a pearl approach until the previous walk has stopped."""


def _miss(record, point):
    misses = [p for p in record.get("misses", []) if p != list(point)]
    record["misses"] = (misses + [list(point)])[-16:]


def _resume(state, record, anchor, hunt):
    """A failed site must never become its own fallback, including old checkpoints."""
    saved = pearl_shelter.saved_center(state)
    alternate = pearl_shelter._point(record.get("alternate"))
    if (saved and alternate == saved and record.get("deferred", 0) >= 2
            and state.custom_data["pearl_shelter"].get("complete") is not True):
        record["dry"] = 2
    if alternate == saved or not record.get("alternate_complete") or alternate in rested_sites(record):
        alternate = None
        record.pop("alternate", None)
        record.pop("alternate_complete", None)
    if saved and saved in rested_sites(record):
        record["dry"] = 2
    if not saved or math.dist(anchor, saved) > 96:
        if alternate and math.dist(anchor, alternate) <= 96:
            # A previous rotation could not build a replacement. Recheck the
            # last completed roof instead of stranding it in the fallback slot.
            state.custom_data["pearl_shelter"] = {"center": list(alternate), "complete": True}
            record.pop("alternate", None)
            record.pop("alternate_complete", None)
            record.update(dry=0, deferred=0)
            hunt.record("fallback", position=alternate, reason="resurvey yielded no replacement")
            return alternate
        return None
    if record.get("dry", 0) < 2:
        return saved

    current = state.custom_data.pop("pearl_shelter")
    _miss(record, saved)
    record.update(dry=0, deferred=0)
    record.pop("alternate", None)
    record.pop("alternate_complete", None)
    if current.get("complete") is True:
        record.update(alternate=list(saved), alternate_complete=True)
    hunt.record("rotate", position=saved, reason="next distinct shelter" if alternate else "resurvey")
    if alternate and math.dist(anchor, alternate) <= 96:
        state.custom_data["pearl_shelter"] = {"center": list(alternate), "complete": True}
        return alternate
    return None


def _refuge(client, state, hunt, deadline, *, local_only=False):
    anchor = _position(_live(client))
    record = state.custom_data.setdefault("pearl_scout", {})
    if local_only:
        if not pearl_shelter.at_partial_site(client, state):
            return None, "left_site"
        saved = pearl_shelter.saved_center(state)
    else:
        saved = _resume(state, record, anchor, hunt)
    visited = {tuple(p) for p in record.get("misses", []) if isinstance(p, list)
               and len(p) == 3 and all(type(n) is int for n in p)}
    queue = [saved] if saved else []
    recovery_checked = False
    stalls = 0
    empty_surveys = 0
    for _ in range(6):
        if time.time() >= deadline:
            return None, "timeout"
        # A remembered roof may be approached at night but must pass prepare()
        # again. Never leave for an exposed construction site near dusk.
        reuse = (queue and queue[0] == saved and
                 state.custom_data.get("pearl_shelter", {}).get("complete") is True)
        if not reuse and not pearl_shelter.build_window(_live(client), starting=True):
            return None, "await_daylight"
        if not queue and local_only:
            return None, "site_deferred"
        # A remote unfinished plan can be missing its whole roof. Only a
        # builder already there can safely price just the remaining blocks.
        if not reuse and not local_only and not (queue and queue[0] == saved
                                                 and pearl_shelter.at_partial_site(client, state)):
            from .inventory import get_inventory

            blocks = get_inventory(client)
            available = sum(blocks.get(item, 0) for item in pearl_shelter.MATERIALS)
            needed = len(tuple(pearl_shelter._build_plan(anchor)))
            if available < needed:
                state.custom_data["pearl_build_shortage"] = True
                hunt.record("shortage", reason=f"need {needed} shelter blocks, have {available}")
                return None, "shelter_materials"
            state.custom_data.pop("pearl_build_shortage", None)
        if not queue:
            seen = pearl_combat.targets(client)
            if seen is None:
                return None, "scan_unavailable"
            target = tuple(seen[0]["position"][k] for k in "xyz") if seen else None
            queue = [p for p in pearl_sites.sites(client, anchor, visited, target=target)
                     if p not in visited]
            hunt.record("survey", position=anchor, reason=f"{len(queue)} candidates, {len(seen)} visible")
            if not queue:
                # Survey rotates its bounded probes through different sectors.
                # Give a dark area beyond the lit yard a chance this hunt.
                empty_surveys += 1
                if empty_surveys < 3:
                    if not _enderman_safety_tick(client):
                        return None, "safety_stop"
                    continue
                record["misses"] = record.get("misses", [])[-4:]
                return None, "no_safe_site"
        goal = queue.pop(0)
        if not _enderman_safety_tick(client):
            return None, "safety_stop"
        if not reuse and not pearl_shelter.build_window(_live(client), starting=True):
            return None, "await_daylight"
        if local_only:
            if not pearl_shelter.at_partial_site(client, state):
                return None, "left_site"
            result = "nearby"
        else:
            result = _travel(client, goal, hunt, deadline)
        if result == "unsafe":
            _miss(record, goal)
            if goal == saved:
                record["interruptions"] = record.get("interruptions", 0) + 1
                if record["interruptions"] >= 2:
                    record.update(dry=2, interruptions=0)
            return None, "travel_interrupted"
        if result == "stalled":
            stalls += 1
            recovery = False
            if not recovery_checked:
                recovery_checked = True
                recovery = pearl_recovery.recover(client, stalled=True)
            if recovery is None:
                if saved == goal:
                    record["dry"] = 2
                return None, "recovery_unverified"
            if recovery:
                anchor = _position(_live(client))
                hunt.record("pillar_recovered", position=anchor)
                queue = [goal]
                continue
            if stalls >= 3:
                return None, "route_stalls"
        else:
            if not _enderman_safety_tick(client):
                return None, "safety_stop"
            record["interruptions"] = 0
            client._pearl_build_progress = 0
            client._pearl_build_stop = None
            center = (pearl_shelter.prepare(client, state, goal, fixed_site=True) if local_only
                      else pearl_shelter.prepare(client, state, goal))
            if center:
                state.custom_data.pop("pearl_build_shortage", None)
                record["misses"] = [p for p in record.get("misses", []) if p != list(center)]
                if saved != center:
                    record["dry"] = 0
                record["deferred"] = 0
                record.pop("build_holds", None)
                hunt.record("shelter_use", position=center, reason="reused" if saved == center else "ready")
                return center, "ready"
            partial = pearl_shelter.saved_center(state)
            reason = client._pearl_build_stop
            if reason == "insufficient_blocks":
                state.custom_data["pearl_build_shortage"] = True
                hunt.record("shortage", position=goal, reason=reason)
                return None, "shelter_materials"
            if reason == "await_daylight":
                return None, reason
            if partial and math.dist(partial, goal) <= 5:
                # prepare resets this counter each visit and increments it only
                # after observing the changed block. Keep the retry budget across
                # checkpoint reloads and site rotation until cover is verified.
                changes = client._pearl_build_progress
                holds = record.get("build_holds", 0)
                if (type(changes) is int and changes > 0
                        and state.custom_data["pearl_shelter"].get("complete") is False):
                    record.update(deferred=0, dry=0)
                    hunt.record("construction_progress", position=partial,
                                reason=f"{changes} changes before {reason}")
                    if type(holds) is int and 0 <= holds < _MAX_BUILD_HOLDS:
                        record["build_holds"] = holds + 1
                        return None, "construction_progress"
                    return None, "shelter_deferred"
                record["deferred"] = record.get("deferred", 0) + 1
                if reason != "no_clear_site" and record["deferred"] < 3:
                    return None, "shelter_deferred"
                _miss(record, partial)
                state.custom_data.pop("pearl_shelter", None)
                record.update(deferred=0, dry=0)
                hunt.record("site_deferred", position=partial, reason=reason or "no progress")
                if reason == "no_clear_site":
                    visited.update((partial, goal))
                    queue.clear()
                    saved = None
                    if not _enderman_safety_tick(client):
                        return None, "safety_stop"
                    continue
                return None, "site_deferred"
            if reason and reason != "no_clear_site":
                return None, reason
        if goal == saved:
            record["dry"] = 2
        visited.add(goal)
        _miss(record, goal)
    return None, "survey_exhausted"


def _return_after_survey(client, state, hunt, reason, deadline):
    """Avoid spending the next retry interval exposed beside a rejected site."""
    from .food_supply import _base_anchor
    from .navigation import recovery_goto

    home = _base_anchor(state)
    if not home or pearl_recovery._pending(client):
        return
    here = _position(_live(client))
    if not 24 < math.dist(here, home) <= 128 or abs(here[1] - home[1]) > 18:
        return
    if pearl_shelter.covered(client, here):
        return
    timeout = min(90, int(deadline - time.time()))
    if timeout < 1 or pearl_shelter._safety_failure(client, here, standing_cell=True):
        hunt.record("return_deferred", position=here, reason=reason)
        return
    hunt.record("return_start", position=here, reason=reason)
    with pearl_shelter.movement_guard(client):
        moved = recovery_goto(client, *home, radius=3, tolerance=3, timeout=timeout,
                              route_guard=lambda s: s.get("dimension") == "minecraft:overworld")
    end = _position(_live(client))
    arrived = bool(moved and math.dist(end, home) <= 4
                   and not pearl_shelter._safety_failure(client, end, standing_cell=True))
    hunt.record("return_home", position=end, reason=reason, success=arrived)


def _resume_watch(client, center, hunt, deadline):
    """Return to verified cover after a defense. Any doubt still ends the hunt."""
    remaining = deadline - time.time()
    if remaining < 1 or pearl_recovery._pending(client):
        return False
    if not defence_walks._settle(
            client, time.monotonic() + min(defence_walks.SETTLE_SECONDS, remaining)):
        return False
    here = _position(_live(client))
    if here != center:
        if math.dist(here, center) > _MAX_RESUME_DISTANCE or not pearl_shelter._safe(client, here):
            return False
        if _travel(client, center, hunt, deadline) != "arrived":
            return False
    if not _enderman_safety_tick(client) or _position(_live(client)) != center:
        return False
    if not pearl_shelter.covered(client, center):
        return False
    hunt.record("resume_watch", position=center, reason="defense settled")
    return True


def _watch(client, center, hunt, target, deadline, *, note=None):
    last_seen = {}
    resumes = 0

    def resume():
        nonlocal resumes
        if resumes >= _MAX_WATCH_RESUMES:
            return False
        resumes += 1
        return _resume_watch(client, center, hunt, deadline)

    night_start = None
    next_report = 0
    living, level, visible, eligible = set(), set(), set(), set()
    while time.time() < deadline:
        if not _enderman_safety_tick(client):
            if resume():
                continue
            return "safety_stop"
        live = _live(client)
        if _position(live) != center:
            # The ambient defense thread can also move the player off the center.
            if resume():
                continue
            return "cover_lost"
        if not pearl_shelter.covered(client, center):
            return "cover_lost"
        pearls = count_item(client, PEARL)
        if pearls >= target:
            return "target_met"
        now = time.time()
        tick = live["world_time"] % 24000
        if live.get("is_raining") is not False:
            return "weather"
        if not 12500 <= tick < 23500:
            if night_start is not None:
                return "dawn"
            if now >= next_report:
                hunt.record("watch", position=center, pearls=pearls, health=live["health"],
                            reason=f"day tick {tick}, waiting for night")
                next_report = now + 60
            time.sleep(2)
            continue
        if night_start is None:
            night_start = now
            next_report = now
        if now - night_start >= _MAX_NIGHT_WATCH:
            return "barren"
        scan = pearl_combat.scan_targets(client)
        if scan is None:
            hunt.record("watch", position=center, pearls=pearls, health=live["health"],
                        reason=f"night tick {tick}, scan unavailable")
            return "scan_unavailable"
        nearby, seen = scan
        living.update(e["uuid"] for e in nearby)
        level.update(e["uuid"] for e in nearby if abs(e["position"]["y"] - center[1]) <= _LEVEL_BAND)
        visible.update(e["uuid"] for e in nearby if e["can_see_player"])
        eligible.update(e["uuid"] for e in seen)
        if now >= next_report:
            if note is not None:
                note(nearby)
            hunt.record("watch", position=center, pearls=pearls, health=live["health"],
                        reason=(f"night tick {tick}, distinct Endermen within 60m since last report: "
                                f"living={len(living)} visible={len(visible)} eligible={len(eligible)} "
                                f"level={len(level)}"))
            living.clear()
            level.clear()
            visible.clear()
            eligible.clear()
            next_report = now + 60
        entity = next((e for e in seen if last_seen.get(e["uuid"], 0) <= now), None)
        if entity is not None:
            last_seen[entity["uuid"]] = now + 30
            hunt.record("encounter", mob_id=entity["id"], distance=entity["distance"])
            result = pearl_combat.engage(client, entity, center, hunt=hunt)
            if result == "busy":
                last_seen[entity["uuid"]] = now + 1
            after = count_item(client, PEARL)
            hunt.record("engagement", reason=result, pearls=after)
            if result in ("gained", "confirmed_kill"):
                hunt.record("confirmed_kill", mob_id=entity["id"])
            if after > pearls:
                hunt.record("pickup", pearls=after)
            if after >= target:
                return "target_met"
            if result in ("unsafe", "no_weapon", "pack_full", "unverified"):
                return result
        time.sleep(1)
    return "timeout"


def hunt_endermen(client, target_count: int = 12, timeout: int = 900, *, state=None, local_only=False) -> int:
    """Collect a total inventory target. A hunt never enters another dimension."""
    state = state if state is not None else SimpleNamespace(custom_data={})
    initial = count_item(client, PEARL)
    if initial >= target_count:
        return initial
    hunt = Hunt(client, target_count, initial)
    center = None
    deadline = time.time() + timeout
    try:
        live = _live(client)
        if pearl_recovery._pending(client):
            reason = "pending_dig_stop_unverified"
        elif _world_difficulty(client, live) == "peaceful":
            reason = "peaceful"
        elif live.get("is_raining") is True:
            reason = "weather"
        elif not _enderman_safety_tick(client):
            reason = "safety_stop"
        else:
            center, reason = _refuge(client, state, hunt, deadline, local_only=local_only)
            if center:
                from .pearl_watch_guard import guard_watch
                with guard_watch(client, center, pearl_shelter.covered):
                    from ..automator.pit_hunt import survey

                    reason = _watch(client, center, hunt, target_count, deadline,
                                    note=lambda seen: survey(client, state, entities=seen, height=center[1]))
            elif not local_only and reason in ("shelter_materials", "site_deferred", "no_safe_site",
                                                "await_daylight", "survey_exhausted"):
                _return_after_survey(client, state, hunt, reason, deadline)
        final = count_item(client, PEARL)
    except (PlayerDeathDetected, SurvivalRecoveryRequired, ProgressRecoveryRequired,
            IncrementalProgressRequired, PacingHoldRequired) as exc:
        hunt.finish(None, type(exc).__name__)
        raise
    except Exception as exc:
        hunt.finish(None, type(exc).__name__)
        logger.exception("Stopping pearl hunt after an unverified observation")
        raise
    record = state.custom_data.setdefault("pearl_scout", {})
    if final > initial:
        record["dry"] = 0
    elif reason in ("barren", "dawn", "timeout"):
        record["dry"] = record.get("dry", 0) + 1
    note_watch(record, center, reason, hunt, final > initial)
    hunt.finish(final, reason)
    if reason == "construction_progress" and final < target_count:
        raise PacingHoldRequired("pearl shelter advanced, recheck partial cover")
    if reason == "await_daylight":
        raise PacingHoldRequired("pearl shelter construction needs clear daylight")
    logger.info("Enderman hunt stopped (%s), %d/%d pearls held", reason, final, target_count)
    return final
