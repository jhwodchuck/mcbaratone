"""Small Nether-aware guards shared by hunting, travel and portal approach."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: Walks toward a portal, each up to 90 s, before giving the candidate up.
PORTAL_APPROACH_ATTEMPTS = 3
PORTAL_RETRY_SETTLE = 3.0
PORTAL_RETRY_MIN_HEALTH = 10.0


def has_night(state: Any) -> bool:
    """Whether night can end a hunt here: the Overworld, or an unnamed dimension.

    Live A1 2026-12-16: world time passing 13000 ended four Nether blaze camps
    as "Night detected".
    """
    dimension = str(state.get("dimension") or "").lower() if isinstance(state, dict) else ""
    return not dimension or "overworld" in dimension


def approach_with_retries(client: Any, portal, travel: Callable[[], bool],
                          read_state: Callable[[], dict]) -> bool:
    """Walk toward a portal, retrying a defended walk while health holds.

    Live A1 2026-12-16: twice a defence cancel one second into the walk to the
    return portal ended the attempt, and the bot stayed among wither
    skeletons and magma cubes until a hoglin killed it.
    """
    for attempt in range(PORTAL_APPROACH_ATTEMPTS):
        if attempt:
            time.sleep(PORTAL_RETRY_SETTLE)
            if float(read_state().get("health", 0) or 0) < PORTAL_RETRY_MIN_HEALTH:
                logger.warning("Not retrying the portal approach at %s below %.0f health",
                               portal, PORTAL_RETRY_MIN_HEALTH)
                return False
            logger.info("Retrying the portal approach at %s (%d/%d)",
                        portal, attempt + 1, PORTAL_APPROACH_ATTEMPTS)
        if travel():
            return True
    return False


__all__ = ["approach_with_retries", "has_night"]
