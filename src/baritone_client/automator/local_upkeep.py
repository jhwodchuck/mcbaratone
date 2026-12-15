"""Restrict local work to outstanding expedition needs while the Nether is next."""

from . import animal_pen, armor_upkeep, bow_kit, gear_recycling, home_works, house_upkeep
from . import iron_stockpile, mining_prep, pack_upkeep, station_jobs, utility_jobs
from .local_opportunity import OpportunityKind as Kind, scheduler_runtime
from .work_retry import prioritize_recovery

FOOD_WORK = {Kind.FOOD_PRODUCTION, Kind.CROP_FARM, Kind.WOOD_FARM, Kind.PACK_UPKEEP,
             Kind.ARMOR_UPKEEP, Kind.GOLD_TRIP, Kind.FARM_PLOT, Kind.FURNACE_BANK, Kind.CHARCOAL_SUPPLY}


def add_offers(offers, client, state, signals, now, ready, trace, *, food_hold):
    """Keep normal rankings, skipping optional surveys during a food hold."""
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
            gear_recycling.select_gear_recycling(client, state, signals, ready(Kind.GEAR_RECYCLING, now)),
        ])
    jobs.extend(home_works.select(state, signals, ready, now))
    jobs.append(pack_upkeep.select_pack_opportunity(client, state, signals, ready(Kind.PACK_UPKEEP, now)))
    if not food_hold:
        jobs.append(bow_kit.select_bow_kit(client, state, signals, ready(Kind.BOW_KIT, now)))
    offers.extend(job for job in jobs if job is not None)
    if food_hold:
        offers[:] = [job for job in offers if job.kind in FOOD_WORK]


def ward_work(client, state, signals, now, ready, trace):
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
    # Use otherwise idle holds for one bounded production job. Re-evaluate
    # departure first next pass so these jobs cannot consume a mining window.
    if not offers:
        offers.extend(home_works.select(state, signals, ready, now))
    prioritize_recovery(scheduler_runtime(state), offers, signals)
    return max(offers, key=lambda job: job.score, default=None)
