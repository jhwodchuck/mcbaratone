"""Shared defense evidence, policy decisions and snapshot completeness."""

from dataclasses import dataclass
from enum import Enum
from typing import Dict, Optional, Tuple


class DefenseMode(str, Enum):
    """Persistent self-defense states."""

    CLEAR = "clear"
    ALERT = "alert"
    EVADE = "evade"
    ENGAGE = "engage"
    RECOVER = "recover"


class AttackStyle(str, Enum):
    """Coarse attack style used by the Milestone A policy."""

    MELEE = "melee"
    RANGED = "ranged"
    EXPLOSIVE = "explosive"
    BOSS = "boss"


@dataclass(frozen=True)
class ThreatProfile:
    """Static defaults for one hostile entity type."""

    severity: float
    style: AttackStyle
    always_evade: bool = False
    conditional: bool = False


@dataclass(frozen=True)
class ThreatAssessment:
    """Scored view of a nearby hostile entity."""

    entity: Dict
    entity_type: str
    distance: float
    closing_speed: float
    score: float
    style: AttackStyle
    always_evade: bool
    reasons: Tuple[str, ...] = ()


@dataclass(frozen=True)
class DefenseDecision:
    """One policy decision and the evidence used to make it."""

    mode: DefenseMode
    reason: str
    primary: Optional[ThreatAssessment] = None


def snapshot_skipped_count(snapshot: Optional[Dict]) -> int:
    """Return incomplete atomic-serialization count; legacy snapshots are complete."""
    if not isinstance(snapshot, dict) or "skipped_count" not in snapshot:
        return 0
    raw_count = snapshot.get("skipped_count")
    try:
        skipped = int(raw_count)
    except (TypeError, ValueError):
        return 1
    if isinstance(raw_count, float) and not raw_count.is_integer():
        return 1
    return skipped if skipped >= 0 else 1
