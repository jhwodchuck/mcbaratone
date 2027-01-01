"""Fresh, read-only evidence that a saved crop-plot height is valid."""

from collections.abc import Mapping
from dataclasses import dataclass

from .. import observability
from .farm_planting import TILLABLE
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
            envelope.get("loaded") is False
            or envelope.get("success") is False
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


def _inspect_plot(client, origin, counts, width) -> PlotEvidence | None:
    """Observe irrigation and supported crops on a saved crop plane.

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
    if type(width) is not int or width not in (5, 7, 9):
        return None
    half = width // 2
    crops = set()
    ripe = set()
    empty_soil = 0
    safe_center = True
    for dx in range(-half, half + 1):
        for dz in range(-half, half + 1):
            soil_position = (x + dx, y, z + dz)
            soil = _block_data(client, soil_position)
            crop = _block_data(client, (x + dx, y + 1, z + dz))
            counts["reads"] += 2
            counts["farmland"] += int(soil is not None and soil["id"] == "minecraft:farmland")
            if soil is not None and soil["id"] == "minecraft:water":
                state = soil.get("state")
                level = state.get("level") if isinstance(state, Mapping) else None
                if not isinstance(level, bool) and str(level) == "0":
                    counts["water"] += 1
            if soil is None or crop is None:
                counts["unread"] += int(soil is None) + int(crop is None)
                return None

            tillable = soil["id"] in TILLABLE
            if abs(dx) + abs(dz) <= 1 and not tillable:
                safe_center = False
            if not (dx or dz) and crop["id"] not in {"minecraft:air", "minecraft:short_grass"}:
                safe_center = False
            if tillable:
                if (dx or dz) and crop["id"] in {"minecraft:air", "minecraft:cave_air", "minecraft:short_grass"}:
                    empty_soil += 1
            if soil["id"] == "minecraft:farmland":
                if crop["id"] in _CROPS:
                    counts["crops"] += 1
                    crops.add(crop["id"])
                    state = crop.get("state")
                    if (crop["id"] in {"minecraft:wheat", "minecraft:carrots"} and isinstance(state, Mapping)
                            and str(state.get("age")) == "7"):
                        ripe.add(crop["id"])

    return PlotEvidence(bool(counts["water"]), frozenset(crops), frozenset(ripe), empty_soil, safe_center)


def inspect_plot(client, origin, *, check=None, ripe_crop=None, width=_PLOT_SIZE) -> PlotEvidence | None:
    """Report incomplete reads separately from fully observed empty plots."""
    counts = dict(water=0, farmland=0, crops=0, unread=0, reads=0)
    plot = _inspect_plot(client, origin, counts, width)
    if check is None:
        return plot
    if not counts["reads"]:
        reason = "invalid_origin"
    elif counts["unread"]:
        reason = "unreadable_block"
    elif not counts["water"]:
        reason = "no_source_water"
    elif not counts["farmland"]:
        reason = "no_farmland"
    elif not counts["crops"]:
        reason = "no_supported_crop"
    elif ripe_crop is not None and ripe_crop not in plot.ripe:
        reason = "requested_crop_not_ripe"
    else:
        return plot
    location = list(origin) if counts["reads"] else None
    try:
        summary = " ".join(f"{name}={value}" for name, value in counts.items())
        prefix = "Refusing native farm harvest" if check == "native_harvest" else "Skipping farm harvest"
        print(f"{prefix}: plot plane is unverified at {location} check={check} reason={reason} {summary}")
        observability.emit_event("farm_plot_rejected", origin=location, check=check,
                                 reason=reason, ripe_crop=ripe_crop, **counts)
    except Exception:
        pass  # Diagnostics must not interfere with the harvest guard.
    return plot


def verified_crop_plot_plane(client, origin, *, ripe_crop=None, width=_PLOT_SIZE) -> bool:
    """Only a complete, irrigated crop plane authorizes native harvesting."""
    plot = inspect_plot(client, origin, check="native_harvest", ripe_crop=ripe_crop, width=width)
    return bool(plot and plot.irrigated and plot.crops
                and (ripe_crop is None or ripe_crop in plot.ripe))
