"""Survey a bunker site beside a camped blaze spawner, and remember it.

Read-only: a survey sends ``get_state``, the nearby-entities read,
``get_view`` and ``get_inventory``, and never places, digs, walks, chats or
cancels. It runs wherever the spawner camp happens to stand, but only looks
when the bot is within reach of the spawner band (a candidate's inner stand
is at most ``CENTRE_REACH`` from the bot), healthy and alone, and at most
every ``SURVEY_INTERVAL`` per spawner.

The result lives in ``custom_data[KEY]``, bound to the world like
:mod:`fortress_recovery`'s records, and is saved with the next checkpoint
heartbeat. It is never a structure, a blueprint, a location or a catalog row.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any, Dict, Mapping, Optional

from . import nether_site
from .nether_site import FACINGS, MAX_FILLS, SHELL_TOTAL, Site
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..observability import emit_diagnostic

logger = logging.getLogger(__name__)

KEY = "nether_outpost"
VERSION = 1
DIMENSION = "minecraft:the_nether"
MAX_SHELTERS = 8
SURVEY_INTERVAL = 1800.0
SKIP_BACKOFF = 300.0
#: Bot-to-spawner distances from which a candidate can land in the band.
RANGE_MIN = nether_site.SPAWNER_MIN - nether_site.CENTRE_REACH
RANGE_MAX = nether_site.SPAWNER_MAX + nether_site.CENTRE_REACH
MIN_HEALTH = 16.0
MIN_FOOD = 14
THREAT_RADIUS = 16
SKIPS = ("out_of_range", "vitals", "threats")
RESULTS = ("site", "no_site")
COBBLESTONE = "minecraft:cobblestone"


def _key(position) -> str:
    return ",".join(str(int(value)) for value in position)


def _int3(value: Any) -> Optional[list]:
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(type(v) is int for v in value):
        return list(value)
    return None


def _finite(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _clean_site(row: Any) -> Optional[dict]:
    """A stored site with every field well formed, or ``None``."""
    if not isinstance(row, dict) or row.get("facing") not in FACINGS:
        return None
    cells = {name: _int3(row.get(name)) for name in ("origin", "inner", "outside", "from")}
    fills = row.get("fills")
    if (any(cell is None for cell in cells.values()) or not isinstance(fills, list)
            or len(fills) > MAX_FILLS or any(_int3(fill) is None for fill in fills)):
        return None
    need = row.get("need")
    if not isinstance(need, dict) or not all(_count(need.get(name)) for name in ("shell", "fill")):
        return None
    if not (_finite(row.get("spawner_distance")) and _finite(row.get("found_at"))
            and row.get("shell_total") == SHELL_TOTAL and _count(row.get("shell_present"))
            and type(row.get("confirmations")) is int and row["confirmations"] >= 1):
        return None
    site = dict(cells, facing=row["facing"], fills=[list(fill) for fill in fills],
                spawner_distance=row["spawner_distance"], shell_total=SHELL_TOTAL,
                shell_present=row["shell_present"], need={"shell": need["shell"], "fill": need["fill"]},
                found_at=row["found_at"], confirmations=row["confirmations"])
    if "invalidated_at" in row:
        if not _finite(row["invalidated_at"]):
            return None
        site["invalidated_at"] = row["invalidated_at"]
    return site


def _clean_entry(key: Any, row: Any) -> Optional[dict]:
    """A stored shelter with every field well formed, or ``None`` to drop it."""
    if not isinstance(row, dict):
        return None
    spawner = _int3(row.get("spawner"))
    skips, rejects = row.get("skips"), row.get("rejects")
    if (spawner is None or key != _key(spawner) or not _count(row.get("surveys"))
            or not isinstance(skips, dict) or not all(_count(skips.get(name)) for name in SKIPS)
            or not isinstance(rejects, dict)
            or not all(isinstance(rule, str) and _count(n) for rule, n in rejects.items())
            or not _finite(row.get("last_survey_at")) or not _finite(row.get("next_survey_at"))
            or row.get("last_result") not in (None, *RESULTS)):
        return None
    site = None
    if row.get("site") is not None:
        site = _clean_site(row["site"])
        if site is None:
            return None
    return {"spawner": spawner, "surveys": row["surveys"], "skips": {name: skips[name] for name in SKIPS},
            "last_survey_at": row["last_survey_at"], "next_survey_at": row["next_survey_at"],
            "last_result": row.get("last_result"), "rejects": dict(rejects), "site": site}


def load_record(data: Mapping[str, Any], world: Any) -> dict:
    """This world's record from ``data``, malformed shelters dropped."""
    record = data.get(KEY) if isinstance(data, Mapping) else None
    shelters = {}
    if isinstance(record, dict) and record.get("world") == world and record.get("version") == VERSION:
        rows = record.get("shelters")
        if isinstance(rows, dict):
            for key, row in rows.items():
                entry = _clean_entry(key, row)
                if entry is not None:
                    shelters[key] = entry
    return {"version": VERSION, "world": world, "dimension": DIMENSION, "shelters": _keep(shelters)}


def _keep(shelters: Dict[str, dict], current: Optional[str] = None) -> Dict[str, dict]:
    ordered = sorted(shelters, key=lambda key: (key == current, shelters[key]["last_survey_at"],
                                                shelters[key]["next_survey_at"], key), reverse=True)
    return {key: shelters[key] for key in ordered[:MAX_SHELTERS]}


def _new_entry(spawner) -> dict:
    return {"spawner": [int(v) for v in spawner], "surveys": 0, "skips": {name: 0 for name in SKIPS},
            "last_survey_at": 0.0, "next_survey_at": 0.0, "last_result": None, "rejects": {}, "site": None}


def carried_stone(counts: Mapping[str, Any]) -> Dict[str, int]:
    """Carried polished stone, in using order, and cobblestone."""
    from ..automator.refined_stone import REFINED

    def count(item):
        value = counts.get(item, 0) if isinstance(counts, Mapping) else 0
        return value if type(value) is int and value > 0 else 0

    return {**{item: count(item) for item in REFINED}, COBBLESTONE: count(COBBLESTONE)}


def would_use(carried: Mapping[str, int], shell: int) -> str:
    """The first polished stone carried in full for the shell, else cobblestone."""
    from ..automator.refined_stone import REFINED

    return next((item for item in REFINED if carried.get(item, 0) >= shell), COBBLESTONE)


def _site_row(site: Site, here, now: float) -> dict:
    return {"origin": list(site.origin), "facing": site.facing, "fills": [list(f) for f in site.fills],
            "spawner_distance": round(site.spawner_distance, 1), "inner": list(site.inner),
            "outside": list(site.outside), "shell_total": SHELL_TOTAL, "shell_present": site.shell_present,
            "need": nether_site.shell_need(site), "found_at": now, "from": list(here), "confirmations": 1}


def _record_result(entry: dict, site: Optional[Site], here, now: float) -> None:
    stored = entry.get("site")
    if site is None:
        entry["last_result"] = "no_site"
        if stored is not None:
            stored["invalidated_at"] = now
        return
    entry["last_result"] = "site"
    row = _site_row(site, here, now)
    # Only an unbroken run of sightings confirms a site: one invalidated by
    # a survey in between starts over.
    if (stored is not None and "invalidated_at" not in stored
            and stored["origin"] == row["origin"] and stored["facing"] == row["facing"]):
        row["confirmations"] = stored["confirmations"] + 1
        row["found_at"] = stored["found_at"]
    entry["site"] = row


def _skip(spawner, entry: dict, reason: str, now: float) -> None:
    entry["skips"][reason] += 1
    if reason != "out_of_range":
        # Being out of range costs one state read and passes as the camp
        # moves, so it never delays a survey from a better spot.
        entry["next_survey_at"] = now + SKIP_BACKOFF
    logger.info("Fortress shelter survey for %s skipped: %s", spawner, reason)
    emit_diagnostic("fortress_shelter_survey_skipped", spawner=list(spawner), reason=reason)


def _gate(client, snapshot: Mapping[str, Any], here, spawner) -> Optional[str]:
    """Why the bot should not look now, or ``None``."""
    if not RANGE_MIN <= math.dist(here, spawner) <= RANGE_MAX:
        return "out_of_range"
    health = snapshot.get("health")
    food = snapshot.get("food_level", snapshot.get("food"))
    if not (_finite(health) and _finite(food)) or health < MIN_HEALTH or food < MIN_FOOD:
        return "vitals"
    from .combat import EntityQueryError, scan_for_threats

    try:
        if scan_for_threats(client, radius=THREAT_RADIUS, raise_on_error=True):
            return "threats"
    except EntityQueryError:
        return "threats"
    return None


def _report(spawner, here, entry: dict, site: Optional[Site], rejects, carried, extra) -> None:
    where = ",".join(map(str, spawner))
    rows = dict(sorted(rejects.items(), key=lambda item: (-item[1], item[0])))
    fields = dict(spawner=list(spawner), result=entry["last_result"], origin=None, facing=None,
                  fills=[], spawner_distance=None, shell_present=None, need=None, carried=carried,
                  would_use=None, confirmations=0, rejects=rows, **extra)
    if site is None:
        detail = " ".join(f"{rule}={count}" for rule, count in rows.items()) or "no candidates"
        print(f"FORTRESS SHELTER: no site for spawner ({where}) from ({','.join(map(str, here))}): {detail}")
    else:
        row = entry["site"]
        need = row["need"]
        use = would_use(carried, need["shell"])
        polished = sum(n for item, n in carried.items() if item != COBBLESTONE)
        fills = need["fill"]
        print(f"FORTRESS SHELTER: site for spawner ({where}) at ({','.join(map(str, row['origin']))}) "
              f"facing {row['facing']}, {row['spawner_distance']} m out, {fills} fill{'' if fills == 1 else 's'}, "
              f"{need['shell']}/{SHELL_TOTAL} shell blocks to place (carrying {polished} polished, "
              f"{carried.get(COBBLESTONE, 0)} cobblestone; would use {use.removeprefix('minecraft:')}) "
              f"[confirmed {row['confirmations']}x]")
        fields.update(origin=row["origin"], facing=row["facing"], fills=row["fills"],
                      spawner_distance=row["spawner_distance"], shell_present=row["shell_present"],
                      need=need, would_use=use, confirmations=row["confirmations"])
    emit_diagnostic("fortress_shelter_plan", **fields)


def _survey(client, recovery, spawner, now: float) -> Optional[Site]:
    from .inventory import get_inventory
    from .nether import _unwrap
    from .nether_travel import nether_position
    from ..automator.storehouse import _view

    record = load_record(recovery.data, recovery.world)
    key = _key(spawner)
    entry = record["shelters"].get(key) or _new_entry(spawner)
    if entry["next_survey_at"] > now:
        return None
    snapshot = _unwrap(client.transport.dispatch("get_state", {}))
    here = nether_position(snapshot)
    if here is None:
        return None
    record["shelters"][key] = entry
    reason = _gate(client, snapshot, here, spawner)
    if reason is None:
        started = time.monotonic()
        blocks = nether_site.voxel_map(_view(client, nether_site.VIEW_RADIUS))
        carried = carried_stone(get_inventory(client))
        site, rejects = nether_site.choose_shelter_site(blocks, here, spawner)
        _record_result(entry, site, here, now)
        entry.update(surveys=entry["surveys"] + 1, last_survey_at=now, rejects=dict(rejects),
                     next_survey_at=now + SURVEY_INTERVAL)
        extra = dict(floor_columns=len(nether_site.floor_map(blocks, here[1])), voxels=len(blocks),
                     seconds=round(time.monotonic() - started, 3))
        _report(spawner, here, entry, site, rejects, carried, extra)
    else:
        site = None
        _skip(spawner, entry, reason, now)
    record["shelters"] = _keep(record["shelters"], key)
    recovery.data[KEY] = record
    return site


def survey_shelter(client, recovery, spawner, *, now: Optional[float] = None) -> Optional[Site]:
    """Survey a bunker site for ``spawner`` from where the bot stands; read-only.

    Never raises, except death and survival interrupts. Returns the site found, or
    ``None`` when there is none, the survey was skipped or it is not yet due.
    """
    if recovery is None or getattr(recovery, "data", None) is None:
        return None
    try:
        return _survey(client, recovery, tuple(spawner), time.time() if now is None else now)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        logger.warning("Fortress shelter survey for %s failed: %s", spawner, exc)
        return None
