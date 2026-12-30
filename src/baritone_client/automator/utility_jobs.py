"""Choose a bounded job from a world- and player-specific local work order.

Jobs are dormant without a plan in the run directory. An exclusive receipt
precedes any input. A partial or ambiguous run cannot be replayed on restart.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import time

from ..common.combat import get_nearby_entities
from ..common.combat_action import exclusive_combat_action
from ..common.defense import assess_threats
from ..common.standoff import without_watched
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..common.utility_blocks import detect_blocks, response_data
from ..common.utility_workflows import CHECKS, execute, runner
from ..world_identity import WorldIdentity
from .local_opportunity import LocalOpportunity, OpportunityKind

PLAN_FILE = "utility_jobs.json"
MAX_JOBS = 64
OVERWORLD = "minecraft:overworld"
NETHER = "minecraft:the_nether"


def _hash(data):
    body = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode()).hexdigest()


def _load(state):
    folder = getattr(state, "checkpoint_dir", None)
    if not isinstance(folder, (str, Path)):
        return None
    path = Path(folder) / PLAN_FILE
    if not path.is_file():
        return None
    if path.stat().st_size > 262144:
        raise ValueError("Plan too large")
    plan = json.loads(path.read_text(encoding="utf-8-sig"))
    if (
        not isinstance(plan, dict)
        or type(plan.get("version")) is not int
        or plan["version"] != 1
        or not isinstance(plan.get("jobs"), list)
        or not 1 <= len(plan["jobs"]) <= MAX_JOBS
        or not isinstance(plan.get("player_uuid"), str)
        or not plan["player_uuid"]
        or not isinstance(plan.get("world_signature"), str)
        or not re.fullmatch("mcbaratone-world-v1:[a-f0-9]{64}", plan["world_signature"])
    ):
        raise ValueError("Invalid utility plan or identity")
    seen = set()
    for job in plan["jobs"]:
        if (
            not isinstance(job, dict)
            or not isinstance(job.get("id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", job["id"])
            or job["id"] in seen
        ):
            raise ValueError("Require unique job IDs")
        seen.add(job["id"])
        runner(job)
        if "position" in job:
            p = job["position"]
            if not isinstance(p, list) or len(p) != 3 or any(type(n) is not int for n in p):
                raise ValueError("Expected exact integer coordinates")
        elif job["action"] not in {"process", "craft"}:
            raise ValueError("Explicit position required")
        if "stock_target" in job:
            if (
                job["action"] not in {"craft", "process"}
                or not _product(job)
                or type(job["stock_target"]) is not int
                or not 1 <= job["stock_target"] <= 256
                or type(job.get("max_runs")) is not int
                or not 1 <= job["max_runs"] <= 64
            ):
                raise ValueError("Stock targets require an output and a bounded run count")
        elif "max_runs" in job:
            raise ValueError("Repeated runs require a stock target")
    return plan


def _product(job):
    if job["action"] == "craft":
        return job.get("expected", {}).get("item_id")
    if job["family"] in {"campfire", "soul_campfire"}:
        return job.get("expected_output")
    return None


def _receipt(state, plan, job, ordinal):
    key = _hash([plan["world_signature"], plan["player_uuid"], job["id"], ordinal])
    return Path(state.checkpoint_dir) / "utility_receipts" / (key[:32] + ".json")


def _next(state, plan, job):
    for n in range(job.get("max_runs", 1)):
        path = _receipt(state, plan, job, n)
        if not path.exists():
            return n
        old = json.loads(path.read_text(encoding="utf-8"))
        if old.get("status") != "verified" or old.get("job_hash") != _hash(job):
            raise ValueError("Reconcile the prior utility attempt before continuing")
    return None


def _dimension(job):
    return NETHER if job["action"] == "charge" else OVERWORLD


def _read(client, route):
    result = response_data(client.transport.dispatch(route, {}))
    if result is None:
        raise RuntimeError("Invalid observation from " + route)
    return result


def _live_guard(client, plan, job):
    live = _read(client, "get_state")
    rail = job["action"] in {"ride", "travel", "dismount", "mount"}
    if (
        WorldIdentity.from_state(live).stable_hash != plan["world_signature"]
        or live.get("entity_uuid") != plan["player_uuid"]
        or live.get("dimension") != _dimension(job)
        or live.get("is_dead") is not False
        or live.get("is_pathing") is not False
        or not rail
        and live.get("is_on_ground") is not True
        or not math.isfinite(live["health"])
        or live["health"] < 16
        or live["food_level"] < 14
        or live["dimension"] == OVERWORLD
        and live["world_time"] % 24000 >= 12000
    ):
        raise RuntimeError("World, player or safety conditions changed")
    threats = assess_threats(get_nearby_entities(client, radius=12, raise_on_error=True), live)
    if without_watched(client, threats, live):
        raise RuntimeError("Threat near work area")
    return live


def _eligible(job, count):
    if "stock_target" in job and count(_product(job)) >= job["stock_target"]:
        return False
    if job["action"] == "craft":
        needed = {}
        for entry in job["inputs"]:
            item = entry["item_id"]
            needed[item] = needed.get(item, 0) + entry["count"]
        return all(count(item) >= amount for item, amount in needed.items())
    if job["action"] == "process" and job.get("item_id"):
        return count(job["item_id"]) >= job.get("quantity", 1)
    return True


def _position(client, job, origin):
    if "position" in job:
        point = job["position"]
    else:
        nearby = detect_blocks(client, job["family"], radius=5, limit=32)
        points = [(r["x"], r["y"], r["z"]) for r in nearby]
        if not points:
            return None
        point = min(points, key=lambda p: math.dist(origin, p))
    if job["action"] in {"ride", "build", "mount", "travel", "validate"} and job.get("route", [None])[
        0
    ] != list(point):
        return None
    return tuple(point) if math.dist(origin, point) <= 5 else None


def select(client, state, signals, ready, trace=None):
    if not ready:
        return None
    try:
        plan = _load(state)
        if not plan:
            return None
        if not (
            signals.observed
            and signals.entities_observed
            and signals.health >= 16
            and signals.food >= 14
            and not signals.nearby_hostiles
            and (signals.dimension == NETHER or signals.safe_for_local_work)
        ):
            return None
        for job in plan["jobs"]:
            ordinal = _next(state, plan, job)
            if (
                ordinal is None
                or signals.dimension != _dimension(job)
                or not _eligible(job, signals.count)
            ):
                continue
            position = _position(client, job, signals.position)
            if position is None:
                continue
            token = _hash([plan, job["id"], ordinal, position])
            return LocalOpportunity(
                OpportunityKind.UTILITY,
                171,
                f"{job['family']} {job['action']}",
                location=position,
                target_item=job["id"],
                utility_token=token,
            )
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        if trace is not None:
            trace.station_gate["utility"] = {"reason": type(exc).__name__}
    return None


def _claim(path, body):
    path.parent.mkdir(exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(body, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())


def _finish(path, body):
    temp = path.with_suffix(".new")
    _claim(temp, body)
    os.replace(temp, path)


def run(client, state, opportunity):
    """Record a durable intent and return progress only after the workflow proves its result."""
    path = None
    try:
        plan = _load(state)
        job = next(j for j in plan["jobs"] if j["id"] == opportunity.target_item)
        ordinal = _next(state, plan, job)
        position = opportunity.location
        if ordinal is None or _hash([plan, job["id"], ordinal, position]) != opportunity.utility_token:
            raise ValueError("Changed plan or attempt")

        def guard():
            return _live_guard(client, plan, job)

        with exclusive_combat_action(client, blocking=False) as acquired:
            if not acquired:
                raise RuntimeError("Controls busy")
            live = guard()
            origin = [live["block_position"][axis] for axis in "xyz"]
            if _position(client, job, origin) != position:
                raise RuntimeError("Target changed")
            caps = _read(client, "get_version")["capabilities"]
            if caps.get("utility_blocks_v1") is not True:
                raise RuntimeError("Missing bridge capabilities")
            if (
                job["action"] in {"mount", "ride", "travel", "dismount"}
                and caps.get("minecart_rider_v1") is not True
            ):
                raise RuntimeError("Missing cart control")
            if job["action"] in {"trade", "lock"} and caps.get("guarded_trade_v1") is not True:
                raise RuntimeError("Missing merchant price guard")
            screen = _read(client, "get_screen")
            if (
                screen.get("type") != "InventoryMenu"
                or screen.get("sync_id") != 0
                or screen.get("cursor_empty") is not True
                or "sign_editor" in screen
            ):
                raise RuntimeError("Busy menu")
            if job["action"] in {"process", "craft"}:
                from ..common.utility_interactions import _inventory

                slots = _inventory(client)
                if not _eligible(job, lambda item: sum(s["count"] for s in slots if s["id"] == item)):
                    raise RuntimeError("Ingredients or stock changed")
            bound = {**job, "position": list(position)}
            record = {
                "job_id": job["id"],
                "job_hash": _hash(job),
                "ordinal": ordinal,
                "status": "pending",
                "position": list(position),
                "started_at": time.time(),
            }
            receipt = _receipt(state, plan, job, ordinal)
            _claim(receipt, record)
            path = receipt
            outcome = execute(client, bound, guard=guard)
            if outcome.get("verified") is not True:
                raise RuntimeError("Missing postcondition")
            guard()
            _finish(
                path,
                {
                    **record,
                    "status": "verified",
                    "finished_at": time.time(),
                    "action": job["action"],
                    "evidence_hash": _hash(outcome),
                },
            )
        productive = (
            job["action"] not in CHECKS
            and outcome.get("contents_verified") is not False
            and not (job["family"] == "conduit" and job["action"] == "activate")
        )
        return True, f"{job['id']} observed {job['action']}", 0, int(productive)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        detail = "reconcile" if path else "deferred"
        return False, f"utility {detail} ({type(exc).__name__})", 0, 0
