"""A hidden spider below a landing should not trap a healthy miner in a defense loop."""
import math

import pytest

from baritone_client.common.defense import assess_threats
from tests.test_defense_occlusion import GROUNDED_PLAYER, sheltered_mob


def frame():
    state = dict(GROUNDED_PLAYER, position=dict(x=0., y=80., z=0.), dimension="minecraft:overworld")
    spider = sheltered_mob("spider", math.hypot(4, 2.9))
    spider["position"].update(x=4, y=77.1)
    return state, spider


@pytest.mark.parametrize("clock", [6000, 16000])
def test_lower_spider_rechecked_when_visible(clock):
    state, spider = frame()
    state["world_time"] = clock
    assert not assess_threats([spider], state)
    spider["can_see_player"] = True
    assert assess_threats([spider], state)


@pytest.mark.parametrize("fault", ["target", "aggression", "motion", "climbing", "invalid", "distance",
                                    "missing", "player_moving", "level", "near", "cave", "falling"])
def test_uncertain_or_actionable_spider(fault):
    state, spider = frame()
    if fault == "target":
        spider["target_id"] = 23
    elif fault == "aggression":
        spider["is_aggressive"] = True
    elif fault == "motion":
        spider["velocity"]["x"] = -.01
    elif fault == "climbing":
        spider["velocity"]["y"] = .1
    elif fault == "invalid":
        spider["velocity"]["x"] = False
    elif fault == "distance":
        spider["distance"] = 4.6
    elif fault == "missing":
        del spider["can_see_player"]
    elif fault == "player_moving":
        state["velocity"] = dict(x=.25, y=0., z=0.)
    elif fault == "level":
        spider["position"].update(x=4.9, y=80.)
    elif fault == "near":
        spider["position"]["x"] = 3
        spider["distance"] = math.hypot(3, 2.9)
    elif fault == "cave":
        spider["type"] = "minecraft:cave_spider"
    elif fault == "falling":
        state["is_on_ground"] = False
    assert assess_threats([spider], state)
