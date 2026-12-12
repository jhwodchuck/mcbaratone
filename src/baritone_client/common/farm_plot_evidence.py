"""Fresh, read-only evidence that a saved crop-plot height is valid."""

from collections.abc import Mapping
from dataclasses import dataclass

from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired


_PLOT_SIZE = 5
_CROPS = {
    "minecraft:wheat",
    "minecraft:carrots",
    "minecraft:potatoes",
    "minecraft:beetroots",
}


def _block_data(client, position):
    """Return a block only when the complete bridge observation is usable."""
    try:
        response = client.transport.dispatch(
            "get_block", dict(zip(("x", "y", "z"), position))
        )
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None
    if not isinstance(response, Mapping):
        return None
    for envelope in (response, response.get("data")):
        if isinstance(envelope, Mapping) and (
            envelope.get("success") is False
            or str(envelope.get("status", "")).casefold()
            in {"error", "failed", "failure"}
            or envelope.get("error") not in (None, "", False)
        ):
            return None
    block = response.get("data", response)
    if not isinstance(block, Mapping):
        return None
    block_id = block.get("id")
    if not isinstance(block_id, str) or not block_id.startswith("minecraft:"):
        return None
    return block


@dataclass(frozen=True)
class PlotEvidence:
    irrigated: bool
    crops: frozenset[str]
    ripe: frozenset[str]
    empty_soil: int
    safe_center: bool


def inspect_plot(client, origin) -> PlotEvidence | None:
    """Observe irrigation and supported crops on a saved 5x5 plane.

    ``origin`` is the soil-level center recorded by farm setup. Water may be
    off-center, but must be a level-0 source on that plane. Only supported
    crop blocks at ``y + 1`` count as a crop. Any missing or
    error response in the declared footprint fails closed; stale metadata or
    a partial observation never authorizes native harvesting.
    """
    if (
        not isinstance(origin, (tuple, list))
        or len(origin) != 3
        or any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in origin
        )
    ):
        return None

    x, y, z = origin
    half = _PLOT_SIZE // 2
    source_water = False
    crops = set()
    ripe = set()
    empty_soil = 0
    safe_center = True
    for dx in range(-half, half + 1):
        for dz in range(-half, half + 1):
            soil_position = (x + dx, y, z + dz)
            soil = _block_data(client, soil_position)
            crop = _block_data(client, (x + dx, y + 1, z + dz))
            if soil is None or crop is None:
                return None

            tillable = soil["id"] in {"minecraft:dirt", "minecraft:grass_block", "minecraft:farmland"}
            if abs(dx) + abs(dz) <= 1 and not tillable:
                safe_center = False
            if not (dx or dz) and crop["id"] not in {"minecraft:air", "minecraft:short_grass"}:
                safe_center = False
            if tillable:
                if (dx or dz) and crop["id"] in {"minecraft:air", "minecraft:cave_air", "minecraft:short_grass"}:
                    empty_soil += 1
            if soil["id"] == "minecraft:farmland":
                if crop["id"] in _CROPS:
                    crops.add(crop["id"])
                    state = crop.get("state")
                    if (crop["id"] in {"minecraft:wheat", "minecraft:carrots"} and isinstance(state, Mapping)
                            and str(state.get("age")) == "7"):
                        ripe.add(crop["id"])
            elif soil["id"] == "minecraft:water":
                state = soil.get("state")
                level = state.get("level") if isinstance(state, Mapping) else None
                if not isinstance(level, bool) and str(level) == "0":
                    source_water = True

    return PlotEvidence(source_water, frozenset(crops), frozenset(ripe), empty_soil, safe_center)


def verified_crop_plot_plane(client, origin, *, ripe_crop=None) -> bool:
    """Only a complete, irrigated crop plane authorizes native harvesting."""
    plot = inspect_plot(client, origin)
    return bool(plot and plot.irrigated and plot.crops
                and (ripe_crop is None or ripe_crop in plot.ripe))
