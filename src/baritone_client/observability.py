"""Low-overhead structured event telemetry for autonomous runs."""

from __future__ import annotations

import contextvars
import hashlib
import json
import os
import platform
import re
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Dict, Optional


_SESSION_ID = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{os.getpid()}"
_LOCK = threading.Lock()
_CURRENT_ATTEMPT: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "mcbaratone_attempt_id", default=None
)
_OUTPUT_DIR = Path(os.environ.get("MC_RUN_DIR", Path.cwd())).resolve()
_CURRENT_OPERATION: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "mcbaratone_operation_id", default=None
)
_CURRENT_PHASE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "mcbaratone_phase", default=None
)
_CURRENT_TASK: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "mcbaratone_task", default=None
)
_SECRET_TOKENS = ("key", "token", "password", "secret", "authorization")
_INVENTORY_LOCK = threading.Lock()
_INVENTORY_COUNTS: Optional[Dict[str, int]] = None
_LAST_STATE_SAMPLE_NS = 0
_RECENT_EVENTS = deque(maxlen=4000)
_ACTIVE_NAVIGATION: Optional[Dict[str, Any]] = None
# A cancel closes the navigation record before its supervisor can say why it
# cancelled (12-15: 243 "cancelled", 0 abort reasons). Keep the cancelled
# record briefly so the supervisor's real outcome can still be linked to it.
_CANCELLED_NAVIGATION: Optional[Dict[str, Any]] = None
_OUTCOME_LINK_NS = 10_000_000_000
_NAV_LOCK = threading.RLock()  # cancels arrive from defence threads mid-walk
_ACTIVE_CONTAINER: Optional[Dict[str, Any]] = None
_PLAYER_DEAD = False
_LAST_POSITION: Optional[Dict[str, Any]] = None
_LAST_CHUNK: Optional[tuple[int, int]] = None
_LAST_ENTITY_SAMPLE_NS = 0
_EVENT_MAX_BYTES = int(
    os.environ.get("MC_EVENT_JOURNAL_MAX_BYTES", str(16 * 1024 * 1024))
)
_EVENT_BACKUPS = max(1, int(os.environ.get("MC_EVENT_JOURNAL_BACKUPS", "3")))
_HISTORY_BYTES = 2 * 1024 * 1024
_HISTORY_FIELDS = {
    "session_start": "source_revision",
    "scheduler_decision": "selected decision goal goal_step seconds_since_progress hold_reason ward_hold_age_s held_phase reserve_before reserve_target gates blaze_rods",
    "nether_attempt": "blaze_rods goal",
    "nether_departure_deferred": "reason gold_ingots gold_total retry_at charged",
    "base_wall_yard": "changed total detail cursor scanned filled skipped",
    "wall_debris": "outcome position block removed candidates protected observed",
    "blaze_hunt": "blaze_rods",
    "pearl_recovery": "success reason steps position",
    "pearl_armor": "reason item repaired remaining chest",
    "pearl_resupply": "reason before after target visits item",
    "pearl_shelter": ("reason position placed trimmed rejections first_rejection stage target face stand "
                      "support support_block target_block expected actual error"),
    "pearl_hunt_start": "hunt_id target initial",
    "pearl_hunt_action": "hunt_id action elapsed_s reason distance mob_id position pearls health success",
    "pearl_hunt_end": ("hunt_id target initial final gained elapsed_s encounters confirmed_kills "
                       "shelter_uses navigation_stalls reason"),
    "blaze_result": "blaze_rods",
    "productive_attempt": "kind progressed kind_streak streak delta detail",
    "storage_access": "chest outcome duration_ms recovery_allowed access_stand",
    "sleep_status": "reason window age_s world_time thundering",
    "sleep_attempt": "trigger before age_s",
    "sleep_outcome": "trigger success detail before after age_s",
    "sleep_mining_hold": "reason phantoms",
    "bed_entered": "evidence",
    "bed_exited": "sleeping_samples wake_requested",
    "mining_torches": "kind before after target attempted retry_at",
    "mining_capacity": "free_after required spare_picks items",
    "pack_space": "free_before free_after required eligible attempted outcome",
    "storage_transfer": "chest outcome items direction free_before free_after capacity",
    "mining_trip": "kind started_at ended_at moves ores_dug stop_reason success returned raw_before raw_after",
    "job_outcome": "kind outcome detail duration_ms before after",
    "tunnel_corridor_refused": "reason position deviation_m",
    "tunnel_route_repeat": "position target ores dug raw repeats outcome",
    "tunnel_waypoint": "reason outcome position target beyond returning",
    "base_wall_pass": "scanned checked total placed open_cells gaps unresolved gates lap_done finished stalled first_issue reason",
    "base_light_audit": "checked total unverified remaining placed pending_columns entrance approach coverage measured inferred dark entrance_light",
    "path_light_check": "position visits threshold outcome reserve block_light coverage outbound",
    "gear_recycling": "item outcome before after reason",
    "cane_machine": "origin placed output gain step error",
    "crafter_machine": "success detail recipe queued pending",
    "machine_materials": "outcome reason shortages suppliers consumer",
    "offhand_action": "context item previous outcome restored reason",
    "shield_damage": "status reason total_tenths blocked_hp from_saved_at saved_at",
    "pen_lead": "family step gap_m reason recovery",
    "pen_yield": "action family before after gate_closed secured success offspring meat_collected detail",
    "furnace_station": "station status block detail loaded collected fuelled",
    "production_yield": "source items",
    "craft_outcome": "item requested produced success reason consumed source phase",
    "workstation_access": "station access_stand verified",
    "production_status": "kind status target unit observed not_before action",
    "blueprint_site_search": "key width depth rejected selected",
    "xp_farm": "reason xp_before xp_after gain next_check",
    "iron_farm_visit": "adults zombies iron_collected poppies_cleared observed_iron replenished_iron blocker",
    "tunnel_defense_start": "defense_id entity_type distance_m position deviation_m",
    "tunnel_defense_end": "defense_id entity_type position deviation_m abort_reason",
    "farm_plot_rejected": "origin reason check water farmland crops unread",
    "food_cycle_observed": "source reserve_before reserve_after reserve_target wheat_harvested carrots_harvested bread_crafted",
}


def _event_path() -> Path:
    path = _OUTPUT_DIR / "telemetry" / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _rotate_event_journal(path: Path, incoming_bytes: int, *, limit=None, backups=None) -> None:
    """Keep each event-journal segment within the configured byte budget."""
    try:
        current_bytes = path.stat().st_size
    except FileNotFoundError:
        return
    if current_bytes + incoming_bytes <= (_EVENT_MAX_BYTES if limit is None else limit):
        return
    backups = _EVENT_BACKUPS if backups is None else backups
    oldest = path.with_name(f"{path.name}.{backups}")
    oldest.unlink(missing_ok=True)
    for index in range(backups - 1, 0, -1):
        source = path.with_name(f"{path.name}.{index}")
        if source.exists():
            source.replace(path.with_name(f"{path.name}.{index + 1}"))
    path.replace(path.with_name(f"{path.name}.1"))


def _safe(value: Any, depth: int = 0) -> Any:
    if depth >= 4:
        return "<max-depth>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= 500 else value[:497] + "..."
    if isinstance(value, dict):
        return {
            str(key): "<redacted>"
            if any(token in str(key).lower() for token in _SECRET_TOKENS)
            else _safe(item, depth + 1)
            for key, item in list(value.items())[:50]
        }
    if isinstance(value, (list, tuple, set)):
        return [_safe(item, depth + 1) for item in list(value)[:50]]
    return _safe(str(value), depth + 1)


def _mining_gates(gates):
    """Retain bounded reason codes and scheduling numbers only."""
    result = {}
    for job in ("gold_trip", "iron_refill", "mining_prep", "brewing", "enchanting"):
        gate = gates.get(job)
        reason = gate.get("reason") if isinstance(gate, dict) else None
        if not isinstance(reason, str) or not re.fullmatch("[a-z][a-z0-9_]{0,63}", reason):
            continue
        if any(token in reason for token in _SECRET_TOKENS):
            continue
        result[job] = {"reason": reason}
        for name in ("policy_score", "not_before"):
            value = gate.get(name)
            if type(value) in (int, float) and 0 <= value < 1e12:
                result[job][name] = value
    return result


def _append_history(directory: Path, record: Dict[str, Any]) -> None:
    """Keep compact decision evidence independent of high-volume movement logs."""
    event = record["event"]
    fields = _HISTORY_FIELDS.get(event)
    if not fields or (event == "storage_transfer" and "outcome" not in record):
        return  # Skip low-level inventory observations without matched evidence.
    compact = {}
    for key in ("event unix_time session_id pid attempt_id " + fields).split():
        if key not in record:
            continue
        value = record[key]
        if event == "scheduler_decision" and key == "gates":
            value = _mining_gates(value) if isinstance(value, dict) else {}
            if not value:
                continue
        elif isinstance(value, str):
            if re.search(r"(?i)authorization|password|secret|token|api[_-]?key|bearer ", value):
                value = "<redacted>"
            elif key == "detail" and re.match(r"^[\w.]+: ", value):
                value = value.partition(":")[0]  # Do not retain exception messages.
            value = value[:200]
        elif key in ("items", "delta", "shortages", "rejected", "consumed") and isinstance(value, dict):
            value = {k[:96]: v for k, v in value.items() if type(v) is int}
        elif key == "suppliers" and isinstance(value, dict):
            value = {k: v for k, v in value.items() if re.fullmatch(r"minecraft:[a-z_]{1,64}", k)
                     and v in ("forestry", "iron_refill", "incidental_mining", "nether",
                               "smelting", "mining", "external_supply")}
        elif key in ("station", "access_stand", "chest", "position", "origin", "target", "beyond") and isinstance(value, list):
            if len(value) != 3 or any(type(n) not in (int, float) for n in value):
                continue
        elif value is not None and not isinstance(value, (bool, int, float)):
            continue
        compact[key] = value
    path = directory / "job_history.jsonl"
    line = (json.dumps(compact, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    _rotate_event_journal(path, len(line), limit=_HISTORY_BYTES, backups=3)
    with path.open("ab") as handle:
        handle.write(line)


def emit_event(event: str, **fields: Any) -> None:
    """Append one bounded JSON event; telemetry failures never stop a bot."""
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "unix_time": time.time(),
        "monotonic_ns": time.monotonic_ns(),
        "event": event,
        "session_id": _SESSION_ID,
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
        "operation_id": _CURRENT_OPERATION.get(),
        "phase": _CURRENT_PHASE.get(),
        "task": _CURRENT_TASK.get(),
    }
    record.update({key: _safe(value) for key, value in fields.items()})
    if attempt := _CURRENT_ATTEMPT.get():
        record["attempt_id"] = attempt
    try:
        line = json.dumps(record, separators=(",", ":"), sort_keys=True)
        with _LOCK:
            _RECENT_EVENTS.append(record)
            path = _event_path()
            try:
                _append_history(path.parent, record)
            except Exception:
                pass  # A full or unavailable history must not suppress the main journal.
            _rotate_event_journal(path, len(line.encode("utf-8")) + 1)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:
        pass


def emit_diagnostic(event: str, **fields: Any) -> None:
    """Keep an unavailable or substituted event sink out of gameplay decisions."""
    try:
        emit_event(event, **fields)
    except Exception:
        pass


def job_attempt(next_step):
    """Correlate a scheduler decision and its synchronous work, even on abort."""
    @wraps(next_step)
    def wrapped(*args, **kwargs):
        start = time.monotonic_ns()
        token = _CURRENT_ATTEMPT.set(uuid.uuid4().hex)
        try:
            try:
                decision = next_step(*args, **kwargs)
            except BaseException as exc:
                emit_diagnostic("job_outcome", outcome="interrupted", detail=type(exc).__name__,
                                duration_ms=(time.monotonic_ns() - start) // 1_000_000)
                raise
            try:
                result = decision.opportunity_result
                if result is not None:
                    fields = dict(kind=result.opportunity.kind.value,
                                  outcome="verified" if result.success else "deferred",
                                  before=result.before, after=result.after, detail=result.detail)
                elif decision.objective is not None:
                    # The caller still has to execute the phase.
                    fields = dict(kind=decision.objective.phase.name, outcome="phase")
                else:
                    fields = dict(outcome="hold", detail=" ".join(decision.reasons))
                emit_diagnostic("job_outcome", **fields,
                                duration_ms=(time.monotonic_ns() - start) // 1_000_000)
            except Exception:
                pass
            return decision
        finally:
            _CURRENT_ATTEMPT.reset(token)

    return wrapped


def _artifact_hashes(output_dir: Path) -> Dict[str, str]:
    hashes: Dict[str, str] = {}
    mods_dir = output_dir.parent / "game" / "mods"
    if not mods_dir.is_dir():
        return hashes
    for pattern in ("baritone-api-fabric-*.jar", "baritone-api-bridge-*.jar"):
        for path in sorted(mods_dir.glob(pattern)):
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest().upper()
                hashes[path.name] = digest
            except OSError:
                continue
    return hashes


def _source_revision() -> Optional[str]:
    """Read this checkout's commit once at startup, never the run directory's."""
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return None
    try:
        revision = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            stderr=subprocess.DEVNULL, timeout=2, text=True,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        ).strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if len(revision) in (40, 64) and all(c in "0123456789abcdef" for c in revision):
        return revision
    return None


def configure_event_journal(output_dir: str | Path) -> None:
    """Point the journal at a run directory and record runtime identity."""
    global _OUTPUT_DIR
    _OUTPUT_DIR = Path(output_dir).resolve()
    emit_diagnostic(
        "session_start",
        source_revision=_source_revision(),
        run_dir=str(_OUTPUT_DIR),
        python=platform.python_version(),
        platform=platform.platform(),
        artifacts=_artifact_hashes(_OUTPUT_DIR),
    )


def _inventory_counts(payload: Dict[str, Any]) -> Dict[str, int]:
    from .inventory_evidence import unwrap_inventory
    payload = unwrap_inventory(payload) or {}
    raw = payload.get("items")
    if raw is None:
        raw = payload.get("inventory")
    if raw is None:
        raw = payload.get("slots")
    counts: Dict[str, int] = {}
    if isinstance(raw, dict):
        for item_id, value in raw.items():
            if isinstance(value, dict):
                count = value.get("count", value.get("quantity", 0))
                normalized_id = value.get("id", value.get("item", item_id))
            else:
                count = value
                normalized_id = item_id
            try:
                counts[str(normalized_id)] = counts.get(str(normalized_id), 0) + int(count)
            except (TypeError, ValueError):
                continue
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id", item.get("item", item.get("name")))
            if not item_id:
                continue
            try:
                count = int(item.get("count", item.get("quantity", 0)))
            except (TypeError, ValueError):
                continue
            counts[str(item_id)] = counts.get(str(item_id), 0) + count
    return counts


def observe_inventory_response(payload: Dict[str, Any]) -> None:
    """Emit item deltas from an inventory response already requested by code."""
    global _INVENTORY_COUNTS
    from .inventory_evidence import valid_inventory
    if not valid_inventory(payload):
        emit_event("inventory_observation_invalid", reason="malformed_or_unavailable")
        return
    counts = _inventory_counts(payload)
    with _INVENTORY_LOCK:
        previous = _INVENTORY_COUNTS
        _INVENTORY_COUNTS = counts
    if previous is None:
        emit_event("inventory_baseline", item_counts=counts, total_items=sum(counts.values()))
        return
    task = (_CURRENT_TASK.get() or "").lower()
    for item_id in sorted(set(previous) | set(counts)):
        before = previous.get(item_id, 0)
        after = counts.get(item_id, 0)
        delta = after - before
        if delta == 0:
            continue
        active_container = (
            _ACTIVE_CONTAINER.get("position")
            if _ACTIVE_CONTAINER
            and time.monotonic_ns() - _ACTIVE_CONTAINER["seen_ns"]
            < 60_000_000_000
            else None
        )
        movement = "inventory_change"
        if active_container is not None:
            movement = "player_to_storage" if delta < 0 else "storage_to_player"
        elif delta < 0 and any(token in task.split() for token in ("bank", "deposit", "store")):
            movement = "player_to_storage"
        elif delta > 0 and "withdraw" in task:
            movement = "storage_to_player"
        elif delta > 0 and any(token in task for token in ("mine", "gather", "harvest")):
            movement = "world_to_player"
        elif delta < 0 and "death" in task:
            movement = "death_loss"
        emit_event(
            "item_delta",
            item_id=item_id,
            before=before,
            after=after,
            delta=delta,
            movement=movement,
            container=active_container,
        )
        if active_container is not None:
            emit_event(
                "storage_transfer",
                item_id=item_id,
                count=abs(delta),
                direction=movement,
                container=active_container,
            )


def observe_state_response(payload: Dict[str, Any]) -> None:
    """Sample existing state responses at most once every five seconds."""
    global _LAST_STATE_SAMPLE_NS, _PLAYER_DEAD, _LAST_POSITION, _LAST_CHUNK
    now_ns = time.monotonic_ns()
    is_dead = bool(payload.get("is_dead")) or (
        payload.get("health") is not None and float(payload.get("health")) <= 0
    )
    if is_dead and not _PLAYER_DEAD:
        _flush_death_blackbox(payload)
    _PLAYER_DEAD = is_dead
    if now_ns - _LAST_STATE_SAMPLE_NS < 5_000_000_000:
        return
    _LAST_STATE_SAMPLE_NS = now_ns
    position = payload.get("block_position", payload.get("position"))
    chunk = None
    if isinstance(position, dict):
        try:
            chunk = (int(float(position["x"])) // 16, int(float(position["z"])) // 16)
            _LAST_POSITION = position
        except (KeyError, TypeError, ValueError):
            chunk = None
    if chunk is not None and chunk != _LAST_CHUNK:
        emit_event(
            "chunk_entered",
            previous_chunk=list(_LAST_CHUNK) if _LAST_CHUNK else None,
            chunk=list(chunk),
            position=position,
        )
        _LAST_CHUNK = chunk
    emit_event(
        "state_sample",
        position=position,
        chunk=list(chunk) if chunk is not None else None,
        health=payload.get("health"),
        food=payload.get("food", payload.get("food_level")),
        dimension=payload.get("dimension"),
        is_dead=payload.get("is_dead"),
        active_process=payload.get("active_process", payload.get("process")),
    )
    if _ACTIVE_NAVIGATION and isinstance(position, dict):
        goal = _ACTIVE_NAVIGATION.get("goal")
        if isinstance(goal, dict) and all(key in goal for key in ("x", "y", "z")):
            try:
                distance = sum(
                    (float(position[key]) - float(goal[key])) ** 2
                    for key in ("x", "y", "z")
                ) ** 0.5
                previous = _ACTIVE_NAVIGATION.get("last_distance")
                _ACTIVE_NAVIGATION["last_distance"] = distance
                improvement = (
                    float(previous) - distance if previous is not None else None
                )
                if improvement is not None and improvement < 0.25:
                    _ACTIVE_NAVIGATION["stalled_samples"] = (
                        _ACTIVE_NAVIGATION.get("stalled_samples", 0) + 1
                    )
                else:
                    _ACTIVE_NAVIGATION["stalled_samples"] = 0
                emit_event(
                    "navigation_progress",
                    navigation_id=_ACTIVE_NAVIGATION["navigation_id"],
                    route=_ACTIVE_NAVIGATION["route"],
                    goal=goal,
                    position=position,
                    remaining_distance=round(distance, 3),
                    distance_improvement=(round(improvement, 3) if improvement is not None else None),
                    elapsed_ms=round(
                        (now_ns - _ACTIVE_NAVIGATION["started_ns"]) / 1_000_000,
                        3,
                    ),
                )
                if _ACTIVE_NAVIGATION.get("stalled_samples") == 6:
                    emit_event(
                        "navigation_stalled",
                        navigation_id=_ACTIVE_NAVIGATION["navigation_id"],
                        route=_ACTIVE_NAVIGATION["route"],
                        goal=goal,
                        position=position,
                        remaining_distance=round(distance, 3),
                        stalled_seconds=30,
                    )
            except (TypeError, ValueError, KeyError):
                pass


def observe_entities_response(payload: Dict[str, Any]) -> None:
    """Summarize nearby entities from responses already requested by the bot."""
    global _LAST_ENTITY_SAMPLE_NS
    now_ns = time.monotonic_ns()
    if now_ns - _LAST_ENTITY_SAMPLE_NS < 10_000_000_000:
        return
    raw = payload.get("entities", payload.get("items", []))
    if not isinstance(raw, list):
        return
    _LAST_ENTITY_SAMPLE_NS = now_ns
    by_type: Dict[str, int] = {}
    nearest_distance: Optional[float] = None
    hostile_tokens = (
        "zombie",
        "skeleton",
        "creeper",
        "spider",
        "witch",
        "drowned",
        "husk",
        "pillager",
        "phantom",
        "warden",
        "enderman",
        "slime",
    )
    hostile_count = 0
    for entity in raw:
        if not isinstance(entity, dict):
            continue
        entity_type = str(entity.get("type", entity.get("id", "unknown")))
        by_type[entity_type] = by_type.get(entity_type, 0) + 1
        if any(token in entity_type.lower() for token in hostile_tokens):
            hostile_count += 1
        if _LAST_POSITION is not None:
            entity_position = entity.get("position", entity)
            if isinstance(entity_position, dict):
                try:
                    distance = sum(
                        (
                            float(entity_position[key])
                            - float(_LAST_POSITION[key])
                        )
                        ** 2
                        for key in ("x", "y", "z")
                    ) ** 0.5
                    nearest_distance = (
                        distance
                        if nearest_distance is None
                        else min(nearest_distance, distance)
                    )
                except (KeyError, TypeError, ValueError):
                    pass
    emit_event(
        "entity_sample",
        total_entities=len(raw),
        hostile_entities=hostile_count,
        nearest_entity_distance=(
            round(nearest_distance, 3) if nearest_distance is not None else None
        ),
        by_type=by_type,
    )


def observe_command_response(
    route: str, payload: Dict[str, Any], response: Dict[str, Any]
) -> None:
    """Track navigation goals and active container context from commands."""
    with _NAV_LOCK:
        _observe_command_response(route, payload, response)


def _observe_command_response(route, payload, response) -> None:
    global _ACTIVE_NAVIGATION, _ACTIVE_CONTAINER, _CANCELLED_NAVIGATION
    effective_route = route
    effective_payload = payload
    if route == "command":
        effective_route = str(payload.get("command", route))
        candidate = payload.get("params")
        if isinstance(candidate, dict):
            effective_payload = candidate
    if effective_route in {"goto", "explore", "mine"}:
        goal = None
        if effective_route == "goto" and all(
            key in effective_payload for key in ("x", "y", "z")
        ):
            goal = {
                key: effective_payload[key] for key in ("x", "y", "z")
            }
        _CANCELLED_NAVIGATION = None
        _ACTIVE_NAVIGATION = {
            "navigation_id": uuid.uuid4().hex,
            "route": effective_route,
            "goal": goal,
            "started_ns": time.monotonic_ns(),
            "last_distance": None,
            "stalled_samples": 0,
        }
        emit_event(
            "navigation_started",
            navigation_id=_ACTIVE_NAVIGATION["navigation_id"],
            route=effective_route,
            goal=goal,
            command_payload=effective_payload,
        )
    elif effective_route in {"cancel", "command/cancel"} and _ACTIVE_NAVIGATION:
        active, source = _ACTIVE_NAVIGATION, threading.current_thread().name
        finish_navigation("cancelled", {"route": effective_route, "cancel_source": source})
        _CANCELLED_NAVIGATION = dict(active, cancel_source=source, cancelled_ns=time.monotonic_ns())
    elif effective_route in {"open_container", "open_chest"}:
        if all(key in effective_payload for key in ("x", "y", "z")):
            _ACTIVE_CONTAINER = {
                "position": [
                    effective_payload["x"],
                    effective_payload["y"],
                    effective_payload["z"],
                ],
                "seen_ns": time.monotonic_ns(),
            }
            emit_event(
                "container_opened",
                position=_ACTIVE_CONTAINER["position"],
                response=response,
            )


def forget_cancelled_navigation() -> None:
    """Start of a supervised walk: an earlier walk's cancel is not its outcome.

    goto_xz walks with chat "#goto", which opens no navigation record, so
    without this its finish could be linked to an unrelated cancelled walk.
    """
    global _CANCELLED_NAVIGATION
    with _NAV_LOCK:
        _CANCELLED_NAVIGATION = None


def finish_navigation(outcome: str, evidence: Optional[Dict[str, Any]] = None) -> bool:
    """Finish active navigation after explicit destination/failure evidence."""
    with _NAV_LOCK:
        return _finish_navigation(outcome, evidence)


def _finish_navigation(outcome: str, evidence: Optional[Dict[str, Any]]) -> bool:
    global _ACTIVE_NAVIGATION
    if not _ACTIVE_NAVIGATION:
        return _link_cancelled_outcome(outcome, evidence)
    navigation = _ACTIVE_NAVIGATION
    _ACTIVE_NAVIGATION = None
    fields: Dict[str, Any] = {
        "navigation_id": navigation["navigation_id"],
        "route": navigation["route"],
        "outcome": str(outcome),
    }
    if isinstance(evidence, dict):
        fields["evidence"] = evidence
    emit_event("navigation_ended", **fields)
    return True


def _link_cancelled_outcome(outcome: str, evidence: Optional[Dict[str, Any]]) -> bool:
    """Emit the supervisor's outcome for a navigation its cancel already closed."""
    global _CANCELLED_NAVIGATION
    cancelled, _CANCELLED_NAVIGATION = _CANCELLED_NAVIGATION, None
    if not cancelled or time.monotonic_ns() - cancelled["cancelled_ns"] > _OUTCOME_LINK_NS:
        return False
    fields: Dict[str, Any] = {
        "navigation_id": cancelled["navigation_id"],
        "route": cancelled["route"],
        "outcome": str(outcome),
        "cancel_source": cancelled["cancel_source"],
    }
    if isinstance(evidence, dict):
        fields["evidence"] = evidence
    emit_event("navigation_outcome", **fields)
    return True


def _flush_death_blackbox(state: Dict[str, Any]) -> None:
    cutoff = time.time() - 60.0
    with _LOCK:
        records = [
            dict(record)
            for record in _RECENT_EVENTS
            if float(record.get("unix_time", 0)) >= cutoff
        ]
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = _OUTPUT_DIR / "telemetry" / f"death_blackbox_{timestamp}.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, separators=(",", ":")) + "\n")
            handle.write(
                json.dumps(
                    {
                        "event": "death_state",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "session_id": _SESSION_ID,
                        "state": _safe(state),
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )
        emit_event(
            "death_blackbox_flushed",
            path=str(path),
            buffered_events=len(records),
        )
    except OSError:
        pass


@dataclass
class Operation:
    operation_id: str
    parent_operation_id: Optional[str]
    kind: str
    name: str
    started_ns: int
    operation_token: contextvars.Token
    phase_token: Optional[contextvars.Token] = None
    task_token: Optional[contextvars.Token] = None


def begin_operation(
    kind: str,
    name: str,
    *,
    phase: Optional[str] = None,
    task: Optional[str] = None,
    **fields: Any,
) -> Operation:
    parent = _CURRENT_OPERATION.get()
    operation_id = uuid.uuid4().hex
    operation_token = _CURRENT_OPERATION.set(operation_id)
    phase_token = _CURRENT_PHASE.set(phase) if phase is not None else None
    task_token = _CURRENT_TASK.set(task) if task is not None else None
    operation = Operation(
        operation_id=operation_id,
        parent_operation_id=parent,
        kind=kind,
        name=name,
        started_ns=time.monotonic_ns(),
        operation_token=operation_token,
        phase_token=phase_token,
        task_token=task_token,
    )
    emit_event(
        f"{kind}_start",
        name=name,
        parent_operation_id=parent,
        **fields,
    )
    return operation


def end_operation(
    operation: Operation,
    outcome: str,
    *,
    reason: str = "",
    **fields: Any,
) -> None:
    duration_ms = (time.monotonic_ns() - operation.started_ns) / 1_000_000
    emit_event(
        f"{operation.kind}_end",
        name=operation.name,
        parent_operation_id=operation.parent_operation_id,
        outcome=outcome,
        reason=reason,
        duration_ms=round(duration_ms, 3),
        **fields,
    )
    if operation.task_token is not None:
        _CURRENT_TASK.reset(operation.task_token)
    if operation.phase_token is not None:
        _CURRENT_PHASE.reset(operation.phase_token)
    _CURRENT_OPERATION.reset(operation.operation_token)
