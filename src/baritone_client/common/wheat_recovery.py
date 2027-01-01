"""Recover wheat production without treating saved plots as current evidence."""

from math import hypot
import time

from .farm_maintenance import plot_on_cooldown
from .farm_plot_evidence import inspect_plot
from .farm_site_travel import approach_candidate, farm_site_fenced
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired


_RADIUS = 24
_RECHECK = 15 * 60
_SOIL = {"minecraft:grass_block", "minecraft:farmland"}


def _key(plot):
    return ",".join(map(str, plot))


def _available(state, worker, plot):
    if plot_on_cooldown(state, plot) or farm_site_fenced(state, plot):
        return False
    return worker.get("wheat_recheck", {}).get(_key(plot), 0) <= time.time()


def _hold(worker, plot, seconds=_RECHECK):
    now = time.time()
    holds = worker.setdefault("wheat_recheck", {})
    holds[_key(plot)] = now + seconds
    worker["wheat_recheck"] = {key: until for key, until in holds.items() if until > now}


def reserve_count(inventory):
    from ..automator.end_readiness import prepared_food_reserve

    return prepared_food_reserve(lambda item: inventory.get(item, 0))


def stock_home_seeds(client, state, target) -> bool:
    """Try one managed chest. Stop the cycle if an attempted transfer is uncertain."""
    from . import food_supply as api
    from .container_transfer import withdraw_bounded_items
    from .food_workstation import _fresh_safe_position, _near_home
    from .storage_catalog import catalog_for
    from .storage_organizer import _managed_rows, _position
    from .storage_safety import storage_retry_ready

    home = api._base_anchor(state)
    if home is None or target <= 0:
        return True
    try:
        if api._count(api.get_inventory(client), api.SEEDS) >= target:
            return True
        here = _fresh_safe_position(client, require_grounded=True)
        if here is None or not _near_home(here, home):
            return True
        catalog = catalog_for(client, state)
        available = {_position(row) for row in catalog.find_item(api.SEEDS)
                     if row["dimension"] == "minecraft:overworld"}
        choices = []
        for row in _managed_rows(catalog):
            pos = _position(row)
            if (row["dimension"] != "minecraft:overworld" or pos not in available
                    or not _near_home(pos, home) or abs(pos[1] - here[1]) > 2
                    or farm_site_fenced(state, pos) or not storage_retry_ready(client, pos)):
                continue
            distance = hypot(pos[0] - here[0], pos[2] - here[2])
            if distance <= 8:
                choices.append((distance, pos))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return True  # Preserve ordinary gathering when no storage action was attempted.
    if not choices:
        return True
    _, pos = min(choices)
    try:
        moved = withdraw_bounded_items(client, pos, [api.SEEDS], target_total=target,
                                       allow_recovery_access=False)
        return (type(moved) is int and moved >= 0
                and not getattr(client, "_storage_survival_abort", False))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def ripe_plots(client, state, worker, known, limit):
    """Prioritize ripe grain, with at most one carrot trip for a short reserve."""
    ready = []
    carrots = []
    # A cycle can outlast the retry timer. Keep rotation coverage independent
    # of travel cooldowns. This history can defer a build but cannot authorize
    # any mutation without a new inspection at the site.
    previous = worker.get("wheat_scan", {})
    scan = {_key(p): previous[_key(p)] for p in known if _key(p) in previous}
    worker["wheat_scan"] = scan
    cursor = int(worker.get("wheat_cursor", 0))
    # One local check before rotating through remote sites. Pace it even
    # when navigation fails, so distant plots still get their turn.
    from ..automator.farm_plot import bed_size, is_plot_center

    home = next((p for p in known if is_plot_center(state, p)), None)
    if home and _available(state, worker, home) and worker.get("home_scan_after", 0) <= time.time():
        worker["home_scan_after"] = time.time() + 300
        evidence = inspect_plot(client, home, check="reserve_scan", width=bed_size(state, home))
        if evidence and evidence.irrigated:
            for crop in ("minecraft:wheat", "minecraft:carrots"):
                if crop in evidence.ripe:
                    return [home], crop
    checked = 0
    for step in range(len(known)):
        plot = known[(cursor + step) % len(known)]
        worker["wheat_cursor"] = (cursor + step + 1) % len(known)
        if not _available(state, worker, plot):
            continue
        evidence = inspect_plot(client, plot, check="reserve_scan", width=bed_size(state, plot) or 5)
        has_wheat = bool(evidence and evidence.irrigated and "minecraft:wheat" in evidence.crops)
        scan[_key(plot)] = "wheat" if has_wheat else "other"
        if evidence is None:
            _hold(worker, plot, 60)
        elif evidence.irrigated and "minecraft:wheat" in evidence.ripe:
            ready.append(plot)
        elif evidence.irrigated and "minecraft:carrots" in evidence.ripe:
            carrots.append(plot)
            if not has_wheat:
                _hold(worker, plot, 60)
        elif evidence.irrigated and not evidence.crops and evidence.empty_soil:
            scan[_key(plot)] = "bare"
        elif not has_wheat:
            _hold(worker, plot)
        checked += 1
        if checked >= limit:
            break
    return (ready, "minecraft:wheat") if ready else (carrots[:1], "minecraft:carrots")


def _local_sites(client, state, worker, anchor, known):
    """Rank exposed soil hints, independently of the exhausted expansion grid."""
    try:
        result = client.transport.dispatch("find_blocks", {
            "blocks": sorted(_SOIL), "center": dict(zip("xyz", anchor)),
            "radius": _RADIUS, "limit": 4096,
        })
        data = result.get("data", result)
        if any(part.get("error") or part.get("success") is False
               or part.get("status") in {"error", "failed", "failure"} for part in (result, data)):
            return []
        soil = {tuple(int(row[k]) for k in "xyz") for row in data["found"]
                if row.get("block") in _SOIL}
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return []

    ax, ay, az = anchor
    ranked = []
    for x, y, z in soil:
        distance = hypot(x - ax, z - az)
        if not 6 <= distance <= _RADIUS or abs(y - ay) > 6:
            continue
        if any(max(abs(x - px), abs(z - pz)) <= 4 for px, _, pz in known):
            continue
        area = sum((x + dx, y, z + dz) in soil for dx in range(-2, 3) for dz in range(-2, 3))
        if area >= 5:
            ranked.append((-area, distance, (x, y, z)))
    return [plot for _, _, plot in sorted(ranked) if _available(state, worker, plot)]


def establish_wheat(client, state, worker, anchor, known):
    """Try one build, proving irrigation and a new supported wheat crop."""
    from . import food_supply as api

    inventory = api.get_inventory(client)
    if api._count(inventory, api.SEEDS) < 1:
        return None
    scan = worker.get("wheat_scan", {})
    eligible = [p for p in known if _available(state, worker, p)]
    if any(scan.get(_key(p)) in {None, "wheat"} for p in eligible):
        return None
    candidates = [p for p in eligible if scan[_key(p)] == "bare"]
    candidates.extend(_local_sites(client, state, worker, anchor, known))
    for plot in candidates[:3]:
        _hold(worker, plot)
        evidence = inspect_plot(client, plot)
        if not evidence or evidence.crops or not evidence.empty_soil:
            continue
        if not evidence.irrigated and not (
            evidence.safe_center and evidence.empty_soil >= 4
            and api._count(inventory, "minecraft:water_bucket")
        ):
            continue
        if not approach_candidate(client, plot) or not api._survival_ready(client):
            return None
        if inspect_plot(client, plot) != evidence:
            return None
        api.establish_wheat_farm(client, *plot, size=5, state=state)
        after = inspect_plot(client, plot)
        if after and after.irrigated and api.WHEAT in after.crops:
            worker["wheat_recheck"].pop(_key(plot), None)
            scan[_key(plot)] = "wheat"
            return plot
        return None
    return None
