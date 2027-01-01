"""Bring a village traveller back up after its route led it into a cave."""

import math
import time

from ..common import pearl_ascent, pearl_egress
from ..common.path_lighting import INTERRUPTS, _read
from ..observability import emit_diagnostic
from .base_wall import wall_bounds
from .pack_upkeep import _at_home

#: The pearl hunt also stops walking and climbs at this depth below home.
DEEP = 16
#: The supervised climb, and every ordinary way home, needs a start this near.
REACH = 128
#: Turns an unfinished return may keep all other work waiting inside REACH.
TRIES = 120
#: Leave a village alone for this long after its route ended in a cave.
AVOID = 6 * 3600
#: Climbing legs refused on one spot before an ordinary walk gets a turn.
REFUSALS = 3
#: Terrain. The floors and roof of a village house are not a cave.
ROCK = pearl_ascent.ROCK - {"minecraft:cobblestone", "minecraft:cobbled_deepslate"}


def _here(client):
    return pearl_egress._cell(_read(client, "get_state"))


def buried(client, here, home):
    """Deep below home under real rock. Neither a valley floor nor a lone bridge counts."""
    if home[1] - here[1] < DEEP:
        return False
    x, y, z = here
    hits = 0
    for level in range(y + 3, home[1] + 25, 3):
        hits += _read(client, "get_block", x=x, y=level, z=z).get("id") in ROCK
        if hits == 2:
            return True
    return False


def climb_out(client, state, book, home):
    """Make one supervised climbing leg per turn until a landing is confirmed.

    Walking is what got the player here: a goal of x and z alone is just as
    happy deeper in the cave, and one live return went further down on every
    retry. Depth or open sky does not end a climb either. A player can stand in
    its own shaft just below the grass, where an ordinary walk cannot leave.
    """
    trip = book["trip"]
    here = _here(client)
    near = math.dist(here, home) <= REACH
    if trip.get("climbing") is not True:
        if not near or not buried(client, here, home):
            return None
        trip["climbing"] = True
        if "pending" not in book:  # An open order must be settled there, and soon.
            book["visits"].append(dict(position=list(trip["destination"]), at=time.time() + AVOID))
    elif not near or (_at_home(here, home) and here[1] >= home[1] - 2):
        return _finish(trip)
    refused = trip.get("refused")
    refused = refused if type(refused) is int else 0
    if refused >= REFUSALS:
        # No landing or no dry rock here. The route guard keeps a walk from
        # this depth from going any deeper.
        trip["refused"] = 0
        return None
    landed = pearl_egress.recover_to_surface(client, home, wall_bounds(state)) is True
    now = _here(client)
    trip["refused"] = refused + 1 if now == here else 0
    emit_diagnostic("village_trip", stage="climb", position=now, returning=True,
                    reason="landed" if landed else "refused" if now == here else "leg")
    if not landed:
        raise ValueError("climbing_home")
    return _finish(trip)


def _finish(trip):
    trip.pop("climbing", None)
    trip.pop("refused", None)


def stalled(client, trip):
    """True once the return has held up everything else for long enough.

    Count only turns from which ordinary recovery could take over.
    """
    try:
        if math.dist(_here(client), trip["home"]) > REACH:
            return False
    except INTERRUPTS:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError, OSError):
        return False  # The return itself reports an unreadable player.
    tries = trip.get("tries")
    trip["tries"] = tries + 1 if type(tries) is int and tries >= 0 else 1
    return trip["tries"] > TRIES
