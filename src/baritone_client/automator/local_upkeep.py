"""Gather already gated local offers for the current objective."""
from ..common.food_supply import _base_anchor
from . import food_opportunity, gameplay_plan
from . import animal_pen, armor_upkeep, bow_kit, gear_recycling, home_works, house_upkeep
from . import iron_stockpile, mining_prep, pack_upkeep, station_jobs, utility_jobs
from .common.crop_opportunity import CROP_ITEMS, PLANTABLE_ITEMS
from .local_opportunity import LocalOpportunity, OpportunityKind as Kind, scheduler_runtime
from .work_retry import prioritize_recovery


def add_crop_offer(candidates, signals, current_time, ready):
    crop_location = food_opportunity.reachable_farm_location(signals)
    crop_reserve = sum(signals.count(item) for item in CROP_ITEMS)
    plantable = sum(signals.count(item) for item in PLANTABLE_ITEMS)
    # Low wheat sends the job only to wheat: on a home whose wheat had failed it farmed the carrots (see pack_upkeep).
    crop_useful = crop_reserve < 32 or (signals.count("minecraft:wheat") < 18 and signals.crop_block == "minecraft:wheat")
    crop_useful = crop_useful and not pack_upkeep.at_limit(signals.inventory, CROP_ITEMS)
    if (
        crop_location is not None
        and crop_useful
        and (signals.crop_location is not None or plantable > 0)
        and ready(Kind.CROP_FARM, current_time)
    ):
        candidates.append(
            LocalOpportunity(
                Kind.CROP_FARM,
                80 + max(0, 32 - crop_reserve),
                "a nearby crop patch can replenish renewable food",
                location=crop_location,
            )
        )



def add_offers(offers, client, state, signals, now, ready, trace, *, plan=None, food_hold=False):
    """Keep normal rankings, skipping optional surveys during a food hold."""
    if food_hold and plan is None:
        plan = gameplay_plan.TurnPlan(step="meals", allowed=gameplay_plan.providers("meals"))
    food_hold = plan is not None and plan.allowed is not None
    jobs = [
        armor_upkeep.select_armor_opportunity(client, signals, ready(Kind.ARMOR_UPKEEP, now), state),
        iron_stockpile.select_mining_job(client, state, signals, now, ready, trace),
    ]
    if not food_hold:
        jobs.extend([
            mining_prep.select_mining_prep(client, state, signals, now, ready, trace),
            house_upkeep.select_house_upkeep_opportunity(state, signals, ready(Kind.HOUSE_UPKEEP, now)),
            house_upkeep.select_wall_opportunity(state, signals, ready(Kind.BASE_WALL, now)),
            animal_pen.select_pen_opportunity(state, signals, ready(Kind.ANIMAL_PEN, now)),
            utility_jobs.select(client, state, signals, ready(Kind.UTILITY, now), trace),
            station_jobs.select(client, state, signals, ready(Kind.WORKSTATION, now), trace),
        ])
    if not food_hold or Kind.GEAR_RECYCLING in plan.allowed:
        jobs.append(gear_recycling.select_gear_recycling(client, state, signals, ready(Kind.GEAR_RECYCLING, now)))
    if not food_hold or _base_anchor(state) is not None:
        jobs.extend(home_works.select(state, signals, ready, now))
    jobs.append(pack_upkeep.select_pack_opportunity(client, state, signals, ready(Kind.PACK_UPKEEP, now)))
    if not food_hold:
        jobs.append(bow_kit.select_bow_kit(client, state, signals, ready(Kind.BOW_KIT, now)))
    offers.extend(job for job in jobs if job is not None)
    if food_hold:
        offers[:] = [job for job in offers if plan.allows(job)]


def yard_audit(state, signals, now, ready, anchor):
    from . import yard_light

    if yard_light.due(state, signals) and ready(Kind.HOUSE_UPKEEP, now):
        return LocalOpportunity(Kind.HOUSE_UPKEEP, 150, "check yard and pen lighting",
                                location=anchor, target_item="yard_light")


def house_turn(state, signals, now, ready, anchor):
    """Alternate the yard audit and house repair, which share one cooldown."""
    audit = yard_audit(state, signals, now, ready, anchor)
    repair = house_upkeep.progression_repair(state, signals, now, ready(Kind.HOUSE_UPKEEP, now))
    history = scheduler_runtime(state).get("opportunities")
    last = history.get(Kind.HOUSE_UPKEEP.value) if isinstance(history, dict) else None
    if audit and repair and isinstance(last, dict) and last.get("target") != "yard_light":
        return audit
    return repair or audit


def production_due(state, signals, now, ready, trace):
    """Maintain existing producers near home. Never start an unrelated build here."""
    from . import furnace_bank

    anchor = _base_anchor(state)
    if (not anchor or not getattr(signals, "inventory_observed", False)
            or not getattr(signals, "safe_for_local_work", False)
            or not pack_upkeep._at_home(getattr(signals, "position", None), anchor)):
        return None
    custom = state.custom_data
    offers = []
    # Progression can bypass normal house and wall work for many nights.
    # Share the existing maintenance turn and cooldown, without opening a build.
    house = house_turn(state, signals, now, ready, anchor)
    if house:
        offers.append(house)
    if furnace_bank.built(state):
        bank = furnace_bank.select_furnace_bank(state, signals, ready(Kind.FURNACE_BANK, now), now=now)
        if bank:
            offers.append(bank)
    from .pearl_armor import needs_resupply

    # A lure can take an underequipped player outside the walls. Keep
    # furnace collection, the yard audit and house repair available during rearming.
    pen = None if needs_resupply(state) else custom.get("animal_pen")
    structures = custom.get("structures")
    registered = structures.get("animal_pen") if isinstance(structures, dict) else None
    if (isinstance(pen, dict) and animal_pen.origin_of(state) is not None
            and (pen.get("finished") is True or (isinstance(registered, dict)
                 and registered.get("origin") == pen.get("origin")))):
        job = animal_pen.select_pen_opportunity(state, signals, ready(Kind.ANIMAL_PEN, now))
        if job:
            offers.append(job)
    if trace is not None:
        trace.offers.extend(offers)
    # Load carried raw materials or collect a booked batch before looking for animals.
    # Otherwise alternate by last visit so an empty bank cannot crowd out the herd.
    history = scheduler_runtime(state).get("opportunities", {})

    slots = (custom.get("furnace_bank") or {}).get("furnaces") if furnace_bank.built(state) else {}
    batches = slots.values() if isinstance(slots, dict) else ()

    def priority(job):
        prior = history.get(job.kind.value) if isinstance(history, dict) else None
        stamp = prior.get("last_attempt") if isinstance(prior, dict) else None
        batch = job.kind is Kind.FURNACE_BANK and (
            any(signals.count(item) for item, _ in furnace_bank.SMELTS)
            or any(isinstance(slot, dict) and slot.get("count") for slot in batches))
        return bool(batch), -(stamp if type(stamp) in (int, float) else 0)

    return max(offers, key=priority, default=None)


def rearm_work(state, signals, now, ready, trace, *, client):
    """Always return control to objective recovery after one cleanup or producer visit."""
    runtime = scheduler_runtime(state)
    if runtime.pop("producer_before_rearm", False):
        return None
    job = None
    free = getattr(signals, "free_pack_slots", None)
    if (type(free) is int and 0 <= free < iron_stockpile.ROOM_WANTED
            and signals.inventory_observed and signals.safe_for_local_work):
        pack = pack_upkeep.select_pack_opportunity(client, state, signals, ready(Kind.PACK_UPKEEP, now))
        if pack is not None and pack.target_item == "pack_space":
            job = pack
            if trace is not None:
                trace.offers.append(pack)
    if job is None:
        job = production_due(state, signals, now, ready, trace)
    if job is not None:
        runtime["producer_before_rearm"] = True
    return job


def departure_work(client, state, signals, now, ready, trace, plan):
    """Spend one turn on urgent kit work or an overdue producer at home."""
    offers = trace.offers if trace is not None else []
    pack = pack_upkeep.select_pack_opportunity(client, state, signals, ready(Kind.PACK_UPKEEP, now))
    if pack is not None and plan.allows(pack):
        offers.append(pack)
    if Kind.ARMOR_UPKEEP in plan.allowed:
        armor = armor_upkeep.select_armor_opportunity(client, signals, ready(Kind.ARMOR_UPKEEP, now), state)
        if armor is not None and plan.allows(armor):
            offers.append(armor)
    runtime = scheduler_runtime(state)
    chosen = gameplay_plan.select_provider(plan, offers, runtime)
    if chosen is None:
        return production_due(state, signals, now, ready, trace)
    # A tidy which could not open another slot must not take every home visit.
    # One open slot suffices for fence withdrawal or collecting one smelted stack.
    history = runtime.get("opportunities")
    prior = history.get(Kind.PACK_UPKEEP.value) if isinstance(history, dict) else None
    if (chosen.kind is Kind.PACK_UPKEEP and isinstance(prior, dict)
            and prior.get("target") == "pack_space" and prior.get("success") is False
            and type(signals.free_pack_slots) is int and signals.free_pack_slots > 0):
        armor = next((job for job in offers if job.kind is Kind.ARMOR_UPKEEP), None)
        return armor or production_due(state, signals, now, ready, trace) or chosen
    return chosen


def ward_work(client, state, signals, now, ready, trace, plan=None):
    """Do not spend a mining window on routine upgrades or pack balancing."""
    offers = trace.offers if trace is not None else []
    armor = armor_upkeep.select_armor_opportunity(client, signals, ready(Kind.ARMOR_UPKEEP, now), state)
    trip = iron_stockpile.select_mining_job(client, state, signals, now, ready, trace)
    prep = mining_prep.select_mining_prep(client, state, signals, now, ready, trace, ward_priority=True)
    pack = pack_upkeep.select_pack_opportunity(client, state, signals, ready(Kind.PACK_UPKEEP, now))
    if armor is not None and armor.score > iron_stockpile.GOLD_TRIP_SCORE:
        offers.append(armor)
    if trip is not None and trip.kind is Kind.IRON_REFILL:
        # Do not spend the gold cooldown filling a machine's iron target.
        # Refill only if home stock cannot cover the pick and its reserve.
        reserve = iron_stockpile.IRON_PICKAXE_MIN_INGOTS
        needed = reserve if iron_stockpile._gold_pickaxe_ready(client) is True else reserve + 3
        stock = trace.mining_stock if trace is not None else iron_stockpile.iron_stock(client, state)
        # Catalog stock is a hint. If the previous attempt could not
        # retrieve it, let the refill run rather than retrying forever.
        history = scheduler_runtime(state).get("opportunities")
        prior = history.get(Kind.MINING_PREP.value) if isinstance(history, dict) else None
        failed = isinstance(prior, dict) and prior.get("success") is False
        if failed and stock is not None and stock < iron_stockpile.LOW_STOCK and (
                iron_stockpile._gold_pickaxe_ready(client, reserve=True) is not True):
            prep = None
        elif stock is not None and stock >= needed:
            if trace is not None:
                trace.mining_reasons[Kind.IRON_REFILL.value] = "ward_priority"
            trip = None
    offers.extend(job for job in (trip, prep) if job is not None)
    if pack is not None and pack.target_item == "pack_space":
        offers.append(pack)
    runtime = scheduler_runtime(state)
    prioritize_recovery(runtime, offers, signals)
    chosen = gameplay_plan.select_provider(plan, offers, runtime)
    if chosen is not None or _base_anchor(state) is None:
        return chosen
    # Only when no departure prerequisite can run, spend one turn on
    # a gated home job. Collect finished gold before unrelated work.
    production = production_due(state, signals, now, ready, trace)
    if production:
        return production
    home = home_works.select(state, signals, ready, now)
    offers.extend(home)
    return (gameplay_plan.select_provider(plan, home, runtime)
            or gameplay_plan.select_provider(None, home, runtime))
