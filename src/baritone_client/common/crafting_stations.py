"""Dispatch specialized crafting operations to their evidence-checking drivers."""

from collections.abc import Mapping
from importlib import import_module

from .utility_blocks import resolve_block
from .utility_recipes import RECIPE_STATIONS

_UTILITY_DRIVERS = {
    **{(station, "craft"): (".utility_recipes", "run_recipe") for station in RECIPE_STATIONS},
    **{
        (station, action): (".utility_production", "run_production")
        for station in ("campfire", "soul_campfire", "composter", "cauldron")
        for action in ("process", "collect")
    },
    ("crafter", "crafter_cycle"): (".utility_circuits", "run_circuit"),
}
_DRIVERS = {
    ("furnace", "tend"): (".furnace_tending", "tend_furnace"),
    ("furnace", "smelt"): (".furnace_processing", "smelt_in_furnace"),
    ("blast_furnace", "smelt"): (".furnace_processing", "smelt_in_furnace"),
    ("smoker", "smelt"): (".furnace_processing", "smelt_in_furnace"),
    ("crafter", "run_machine"): ("..automator.crafter_machine", "_run_machine"),
}
_HOME_STATIONS = {"brewing_stand", "enchanting_table"}


def supports_station_job(station, action):
    """Whether a canonical family and action name form an explicit utility job."""
    return (station, action) in _UTILITY_DRIVERS


def run_station_job(client, job, *, guard):
    """Invoke an explicit utility driver through the checked utility transport."""
    module, function = _UTILITY_DRIVERS[(job["family"], job["action"])]
    return getattr(import_module(module, __package__), function)(client, job, guard=guard)


def run_station(client, station, *, action, **kwargs):
    """Run one allow-listed operation, returning the driver's verified result.

    Explicit utility jobs take ``job`` and a safety ``guard``. A home brewing
    or enchanting visit takes the scheduled ``job`` and automation ``state``.
    A crafter machine takes its configured automation ``state``.
    Furnace ``tend`` takes ``position`` and optional ``load``, ``output`` and
    ``fuel``. Blocking ``smelt`` takes ``furnace_pos``, ``input_id``,
    ``fuel_id``, ``output_id`` and optional ``output_count`` and ``wait_per_item``.
    """
    family = resolve_block(station)
    if family is None or not isinstance(action, str):
        raise ValueError("Unsupported crafting station or action")
    key = (family.name, action)
    if supports_station_job(*key):
        job = kwargs.get("job")
        if not isinstance(job, Mapping) or (job.get("family"), job.get("action")) != key:
            raise ValueError("Job family and action must match the requested station operation")
        from .utility_workflows import execute

        return execute(client, **kwargs)
    if action == "visit" and family.name in _HOME_STATIONS:
        from ..automator import station_jobs

        if station_jobs.station_for_job(kwargs["job"]) != family.ids[0]:
            raise ValueError("Scheduled job does not match the requested station")
        return station_jobs.run(client, **kwargs)
    driver = _DRIVERS.get(key)
    if driver is None:
        raise ValueError(f"Unsupported crafting station operation {family.name}/{action}")
    module, function = driver
    return getattr(import_module(module, __package__), function)(client, **kwargs)
