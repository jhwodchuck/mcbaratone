"""Provision missing home stations and use verified empty stations."""

import time

from ..common import workstations as ws
from ..common.chest_pairs import _data
from ..common.combat import get_nearby_entities
from ..common.combat_action import exclusive_combat_action
from ..common.container_reads import _stand_block, approach_container, remember_access
from ..common.defense import assess_threats
from ..common.standoff import without_watched
from ..common.food_supply import _base_anchor
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..observability import emit_diagnostic
from .gear_recycling import _inventory
from .local_opportunity import LocalOpportunity, OpportunityKind
from .pack_upkeep import _at_home
from . import station_supplies, station_provision

MC = "minecraft:"
LAPIS = MC + "lapis_lazuli"
POWDER = MC + "blaze_powder"
WART = MC + "nether_wart"
POTION = MC + "potion"
STATIONS = {"brewing": MC + "brewing_stand", "enchanting": MC + "enchanting_table"}
SCORES = {"brewing": 173, "enchanting": 168}
MIXES = {"fire_resistance": MC + "magma_cream", "healing": MC + "glistering_melon_slice"}
TOOLS = {MC + material + "_" + tool: clues
         for tool, clues in (("pickaxe", ("fortune", "efficiency", "unbreaking")),
                             ("boots", ("feather_falling", "protection", "unbreaking")),
                             ("chestplate", ("protection", "fire_protection", "unbreaking")),
                             ("leggings", ("protection", "fire_protection", "unbreaking")),
                             ("helmet", ("protection", "respiration", "unbreaking")))
         for material in ("netherite", "diamond", "iron")}


def require(test, reason):
    if not test:
        raise ValueError(reason)


def potion(s):
    contents = s.get("components", {}).get("minecraft:potion_contents", {})
    if s["id"] == POTION and s["count"] == 1 and contents.get("custom_effects") is False:
        return contents.get("id", "").removeprefix(MC)
    return ""


def count(pack, item):
    return sum(s["count"] for s in pack if s["id"] == item)


def brew_plan(pack):
    bottles = [potion(s) for s in pack]
    for goal, ingredient in MIXES.items():
        if any(name in (goal, "long_" + goal, "strong_" + goal) for name in bottles):
            continue
        if count(pack, ingredient):
            if "awkward" in bottles:
                return goal, "awkward", [ingredient]
            if "water" in bottles and count(pack, WART):
                return goal, "water", [WART, ingredient]
    return None


def tool(pack):
    # Do not enchant a second example of the same tool while carrying a finished one.
    for item in TOOLS:
        if any(s["id"] == item and s.get("enchantments") for s in pack):
            continue
        eligible = [s for s in pack if s["id"] == item and s["count"] == 1
                    and s.get("plain_for_repair") is True and s.get("enchantments") == []
                    and 0 <= s["damage"] <= s["max_damage"] // 3]
        if eligible:
            return min(eligible, key=lambda s: s["damage"])
    return None


def best_offer(table, item):
    info = table["enchanting"]
    ranked = []
    for offer in info["offers"]:
        index = offer["index"]
        clue = offer.get("clue", "").removeprefix(MC)
        if (offer.get("available") is True and clue in TOOLS[item]
                and offer["level_cost"] == offer["lapis_cost"] == index + 1
                and info["player_level"] >= max(offer["required_level"], 30 + index + 1)
                and info["lapis"] >= 3 + index + 1 and offer["clue_level"] > 0):
            ranked.append((TOOLS[item].index(clue), -offer["clue_level"], index))
    return min(ranked)[2] if ranked else None


def select(client, state, signals, ready, trace=None):
    reasons = {kind: {"reason": "cooldown" if not ready else "unsafe_or_away",
                      "policy_score": score} for kind, score in SCORES.items()}
    if trace is not None:
        trace.station_gate.update(reasons)
    anchor = _base_anchor(state)
    if not (ready and anchor and signals.safe_for_local_work and not signals.nearby_hostiles
            and signals.dimension == MC + "overworld" and _at_home(signals.position, anchor)):
        return None
    try:
        candidates = []
        storage = bool(getattr(state, "checkpoint_dir", None))
        for kind, block in STATIONS.items():
            gate = reasons[kind]
            if kind == "brewing" and not storage and not (signals.count(POTION) and any(signals.count(i) for i in MIXES.values())):
                gate["reason"] = "need_bottle_or_ingredient"
            elif kind == "enchanting" and (signals.experience_level < 31 or not storage and signals.count(LAPIS) < 4):
                gate["reason"] = "xp_or_lapis_reserve"
            else:
                gate["reason"] = "station_unverified"
                candidates.append(block)
        if not candidates:
            return None
        found = station_provision.scan(client, anchor, candidates)
        if found.get("dimension") != MC + "overworld":
            return None
        # A busy stand or a poor table offer should not monopolize future visits.
        last = state.custom_data.get("adaptive_scheduler", {}).get("opportunities", {}).get("workstation", {})
        order = list(STATIONS)
        if last.get("success") is False and last.get("target") in MIXES:
            order.reverse()
        build = None
        for kind in order:
            block = STATIONS[kind]
            if block not in candidates:
                continue
            gate = reasons[kind]
            nearby = [tuple(row[a] for a in "xyz") for row in found["found"] if row["block"] == block]
            nearby = [p for p in nearby if _at_home(p, anchor)]
            if not nearby:
                if station_provision.complete(found, anchor):
                    gate["reason"] = "no_home_station"
                    if build is None:
                        build = station_provision.offer(client, state, anchor, kind, block, found, gate)
                continue
            pack = _inventory(client)[9:45]
            if sum(s["count"] == 0 for s in pack) < 2:
                gate["reason"] = "need_pack_space"
                continue
            target = station_supplies.plan(client, state, pack, kind)
            if not target:
                gate["reason"] = "no_useful_mix" if kind == "brewing" else "no_eligible_gear"
                continue
            gate["reason"] = "offered"
            pos = min(nearby, key=lambda p: sum((a-b)**2 for a, b in zip(p, signals.position)))
            return LocalOpportunity(OpportunityKind.WORKSTATION, SCORES[kind],
                                    f"{kind} at home for {target}", location=pos, target_item=target)
        return build
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        for gate in reasons.values():
            if gate["reason"] == "station_unverified":
                gate["reason"] = "observation_failed"
    return None


def safe(client, anchor):
    live = _data(client.transport.dispatch("get_state", {}))
    require(live.get("dimension") == MC + "overworld" and live.get("is_dead") is False
            and live.get("is_pathing") is False and live.get("is_on_ground") is True
            and live.get("world_time", 12000) % 24000 < 12000
            and live.get("health", 0) >= 16 and live.get("food_level", 0) >= 14
            and _at_home([live["block_position"][a] for a in "xyz"], anchor), "unsafe_or_away")
    threats = assess_threats(get_nearby_entities(client, radius=12, raise_on_error=True), live)
    require(not without_watched(client, threats, live), "nearby_threat")


def refresh(client, screen, kind):
    current = ws.inspect(client, kind)
    require(current["sync_id"] == screen["sync_id"] and current.get("cursor_empty") is True,
            "changed_menu")
    return current


def transfer(client, screen, kind, slot):
    ws.click(client, screen, slot)
    return refresh(client, screen, kind)


def put_one(client, screen, item, dest):
    source = next(s for s in screen["slots"][5:] if s["id"] == item)
    require(not screen["slots"][dest]["count"] and screen.get("cursor_empty") is True, "occupied_slot")
    ws.click(client, screen, source["slot"], action="PICKUP")
    held = ws.inspect(client, "brewing")
    require(held["sync_id"] == screen["sync_id"] and not held["slots"][dest]["count"]
            and not held["slots"][source["slot"]]["count"] and held["cursor"]["id"] == item
            and held["cursor"]["count"] == source["count"], "pickup_changed")
    ws.click(client, held, dest, action="PICKUP", button=1)
    if source["count"] > 1:
        rest = ws.inspect(client, "brewing")
        require(rest["sync_id"] == screen["sync_id"] and rest["cursor"]["id"] == item
                and rest["cursor"]["count"] == source["count"] - 1
                and not rest["slots"][source["slot"]]["count"], "remainder_changed")
        ws.click(client, rest, source["slot"], action="PICKUP")
    return refresh(client, screen, "brewing")


def enchant(client, screen, target, guard):
    pack = screen["slots"][2:]
    item = tool(pack)
    require(item and item["id"] == target and count(pack, LAPIS) >= 4, "gear_or_lapis_changed")
    screen = transfer(client, screen, "enchanting", item["slot"])
    require(same(screen["slots"][0], item), "wrong_item")
    lapis = max((s for s in screen["slots"][2:] if s["id"] == LAPIS), key=lambda s: s["count"])
    screen = transfer(client, screen, "enchanting", lapis["slot"])
    guard()
    screen = refresh(client, screen, "enchanting")
    require(same(screen["slots"][0], item), "gear_changed")
    index = best_offer(screen, target)
    require(index is not None, "no_affordable_useful_offer")
    offer = screen["enchanting"]["offers"][index]
    result = ws.select_enchantment(client, screen, index)
    current = refresh(client, screen, "enchanting")
    require(same(current["slots"][0], result), "output_changed")
    after = transfer(client, current, "enchanting", 0)
    require(not after["slots"][0]["count"], "output_not_collected")
    return result, f"{target} {offer['clue']} {offer['clue_level']} cost {index + 1}"


def same(a, b):
    return {**a, "slot": 0} == {**b, "slot": 0}


def brew(client, screen, target, guard):
    pack = screen["slots"][5:]
    plan = brew_plan(pack)
    require(plan and plan[0] == target, "brew_inputs_changed")
    goal, base, ingredients = plan
    info = screen["brewing"]
    require(info["ticks_remaining"] == 0, "busy_stand")
    if info["fuel"] < len(ingredients):
        # Keep enough blaze material for twelve eyes. Never consume a rod here.
        reserve = count(pack, POWDER) + 2 * count(pack, MC + "blaze_rod") + count(pack, MC + "ender_eye")
        require(count(pack, POWDER) and reserve > 12, "eye_fuel_reserve")
        screen = put_one(client, screen, POWDER, 4)
        for _ in range(12):
            if screen["brewing"]["fuel"] >= len(ingredients) or screen["slots"][4]["id"] == POWDER:
                break
            time.sleep(0.1)
            screen = refresh(client, screen, "brewing")
        require(screen["brewing"]["fuel"] >= len(ingredients) or screen["slots"][4]["id"] == POWDER,
                "fuel_unverified")
    bottle = next(s for s in screen["slots"][5:] if potion(s) == base)
    screen = transfer(client, screen, "brewing", bottle["slot"])
    require(potion(screen["slots"][0]) == base, "bottle_not_loaded")
    for ingredient in ingredients:
        guard()
        require(any(s["id"] == ingredient and s["slot"] in screen["brewing"]["ingredient_candidates"]
                    for s in screen["slots"][5:]), "invalid_mix")
        loaded = put_one(client, screen, ingredient, 3)
        expected = "awkward" if ingredient == WART else goal
        require(loaded["slots"][3]["id"] == ingredient and loaded["slots"][3]["count"] == 1
                and not any(s["count"] for s in loaded["slots"][1:3]), "stand_changed")
        results = ws.wait_for_brew(client, loaded, guard=guard)
        require(len(results) == 1 and potion(results[0]) == expected, "unexpected_potion")
        screen = refresh(client, screen, "brewing")
        require(potion(screen["slots"][0]) == expected, "bottle_changed")
    result = screen["slots"][0]
    after = transfer(client, screen, "brewing", 0)
    require(not after["slots"][0]["count"], "bottle_not_collected")
    return result, goal


def visit(client, kind, pos, target, guard):
    require(_stand_block(client, *pos) == STATIONS[kind], "station_changed")
    original = _inventory(client)[9:45]
    require(sum(not s["count"] for s in original) >= 2, "need_pack_space")
    coords = dict(zip("xyz", pos))
    try:
        _data(client.transport.dispatch("interact_block", coords))
        for _ in range(15):
            raw = _data(client.transport.dispatch("get_screen", {}))
            if raw.get("sync_id") != 0:
                break
            time.sleep(0.1)
        screen = ws.inspect(client, kind)
    except Exception:
        remember_access(client, pos, False)
        raise
    remember_access(client, pos, True)
    require(screen.get("cursor_empty") is True, "occupied_cursor")
    try:
        require(not any(s["count"] for s in screen["slots"][:-36]), "occupied_station")
        guard()
        result, detail = (brew if kind == "brewing" else enchant)(client, screen, target, guard)
    finally:
        # Closing a table returns remaining lapis and unenchanted input. A stand
        # retains its contents. Never empty an unfamiliar or interrupted stand.
        refresh(client, screen, kind)
        client.transport.dispatch("close_screen", {})
    for _ in range(10):
        if _data(client.transport.dispatch("get_screen", {})).get("sync_id") == 0:
            break
        time.sleep(0.1)
    final = _inventory(client)[9:45]
    require(sum(same(s, result) for s in final) > sum(same(s, result) for s in original),
            "pack_output_unverified")
    return detail


def _kind_for_target(target):
    return "brewing" if target in MIXES else "enchanting"


def visit_job(client, state, job):
    from ..common.crafting_stations import run_station

    return run_station(client, station_for_job(job), action="visit", state=state, job=job)


def station_for_job(job):
    if job.target_item in STATIONS.values():
        return job.target_item
    return STATIONS[_kind_for_target(job.target_item)]


def run(client, state, job):
    anchor = _base_anchor(state)
    if job.target_item in STATIONS.values():
        return station_provision.run(client, state, job, anchor)
    kind = _kind_for_target(job.target_item)

    def guard():
        safe(client, anchor)

    try:
        require(anchor and _at_home(job.location, anchor), "away_from_home")
        caps = _data(client.transport.dispatch("get_version", {}))["capabilities"]
        require(caps.get(kind + "_v1") is True and caps.get("workstation_click_guard_v1") is True,
                "unsupported_bridge")
        guard()
        require(_stand_block(client, *job.location) == STATIONS[kind], "station_changed")
        station_supplies.acquire(client, state, kind, job.target_item)
        guard()
        _inventory(client)
        require(approach_container(client, job.location), "station_unreachable")
        with exclusive_combat_action(client, blocking=False) as acquired:
            require(acquired, "controls_busy")
            guard()
            detail = visit(client, kind, job.location, job.target_item, guard)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else type(exc).__name__
        emit_diagnostic("workstation_visit", station=kind, target=job.target_item, outcome="deferred", reason=detail)
        return False, f"{kind} deferred ({detail})", 0, 0
    emit_diagnostic("workstation_visit", station=kind, target=job.target_item, outcome="verified", detail=detail)
    return True, f"{kind} verified {detail}", 0, 1
