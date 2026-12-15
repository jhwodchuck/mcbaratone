"""Bounded dependency planning over the offline crafting catalog."""

from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache

from .crafting_engine import RECIPES, _allocate, table_slots


class PlanningError(ValueError):
    """A plan could not be completed within its inventory and policy constraints."""

    def __init__(self, reason, missing=None):
        super().__init__(reason)
        self.missing = dict(missing or {})


@dataclass(frozen=True)
class _Need:
    choices: tuple
    amount: int
    ancestors: frozenset = frozenset()
    slot: int = 0


@dataclass(frozen=True)
class _Craft:
    item: str
    output: int
    slots: int


@dataclass(frozen=True)
class _State:
    remaining: tuple
    pack: Counter
    pulled: Counter
    crafts: tuple = ()
    placed: tuple = ()
    missing: Counter = field(default_factory=Counter)


def plan(counts, targets, *, allowed=None, recipes=RECIPES, max_crafts=128, max_steps=20000,
         stock=None, pulls=None, max_pulls=None, reserves=None, diagnose_missing=True):
    """Plan individual crafts to finish with absolute target counts.

    A target may accept several item IDs separated by pipes. Stock is optional
    withdrawable inventory. On success, pulls receives the amounts to withdraw
    before crafting. A reserve is added to the final bill only when a craft
    consumes that item.
    """
    if any(type(n) is not int or n < 0 for n in targets.values()):
        raise ValueError("invalid_target_count")
    counts = +Counter(counts)
    stock = +Counter(stock or {})
    reserves = reserves or {}
    needs = [_Need(tuple(dict.fromkeys(item.split("|"))), n) for item, n in targets.items() if n]
    needs.sort(key=lambda need: len(need.choices))

    @lru_cache(None)
    def variants(item):
        primary = recipes.get(item) if allowed is None or item in allowed else None
        if not primary:
            return ()
        return tuple(
            (recipe, tuple(sorted(
                ((slot, tuple(dict.fromkeys(choices))) for slot, choices in table_slots(recipe)),
                key=lambda cell: (len(cell[1]), cell[1][0].endswith("_planks")),
            )))
            for recipe in (primary, *primary.get("variants", ()))
            if type(recipe["output"]) is int and recipe["output"] > 0 and any(recipe["grid"])
        )

    # Ignore quantities for this pass. Any actual plan must derive its ingredients
    # from at least one seed already present in the pack or stock.
    reachable = {item for item in counts.keys() | stock.keys() if counts.get(item, 0) + stock[item] > 0}
    unproven = set(recipes if allowed is None else allowed) - reachable
    while unproven:
        proven = {
            item for item in unproven
            if any(all(reachable.intersection(choices) for _, choices in slots)
                   for _, slots in variants(item))
        }
        if not proven:
            break
        reachable.update(proven)
        unproven.difference_update(proven)

    def search(simulate_missing):
        failure = None

        def rejected(reason, missing=None):
            nonlocal failure
            if failure is None or reason in ("craft_limit", "withdrawal_limit"):
                failure = PlanningError(reason, missing)

        def expand(state):
            task, *rest = state.remaining
            rest = tuple(rest)
            pack, pulled, crafts, placed, missing = (
                state.pack, state.pulled, state.crafts, state.placed, state.missing
            )
            if isinstance(task, _Craft):
                if len(crafts) >= max_crafts:
                    rejected("craft_limit")
                    return
                cells = tuple(sorted(placed[-task.slots:], key=lambda cell: cell[1]))
                updated = pack.copy()
                updated[task.item] += task.output
                first_reserves = reserves.keys() & {item for item, _ in cells}
                for _, previous, _ in crafts:
                    first_reserves.difference_update(item for item, _ in previous)
                rest += tuple(_Need((item,), reserves[item]) for item in reserves if item in first_reserves
                              and reserves[item] > 0)
                yield _State(rest, updated, pulled, crafts + ((task.item, cells, task.output),),
                             placed[:-task.slots], missing)
                return

            ordered = sorted(task.choices, key=lambda item: (pack[item] > 0, stock[item] > pulled[item],
                                                             item in reachable), reverse=True)
            for item in ordered:
                if not simulate_missing and item not in reachable:
                    rejected("missing_" + item.removeprefix("minecraft:"), {item: task.amount})
                    continue
                amount = task.amount if len(task.choices) == 1 else 1
                carried = min(pack[item], amount)
                withdrawal = min(amount - carried, stock[item] - pulled[item])
                if withdrawal and max_pulls is not None and item not in pulled and len(pulled) >= max_pulls:
                    rejected("withdrawal_limit")
                    withdrawal = 0
                used = carried + withdrawal
                if used:
                    updated, newly_pulled = pack.copy(), pulled.copy()
                    updated[item] -= carried
                    if withdrawal:
                        newly_pulled[item] += withdrawal
                    next_task = (_Need(task.choices, task.amount - used, task.ancestors, task.slot),)
                    cells = placed + ((item, task.slot),) if task.slot else placed
                    yield _State((next_task if used < task.amount else ()) + rest,
                                 updated, newly_pulled, crafts, cells, missing)
                    if used == amount:
                        continue

                if item in task.ancestors:
                    rejected("recipe_cycle")
                    continue
                options = variants(item)
                if used:
                    # A duplication recipe needs access to the carried seed
                    # that the direct allocation branch reserved for the target.
                    options = tuple((recipe, slots) for recipe, slots in options
                                    if any(item in choices for _, choices in slots))
                    if not options:
                        continue
                if options:
                    if len(crafts) + len(task.ancestors) >= max_crafts:
                        rejected("craft_limit")
                        continue
                    if len(options) > 1:
                        # Use a carried variant before making its alternative's inputs.
                        options = sorted(options, key=lambda option: not _allocate(option[0], pack))
                    nested = task.ancestors | {item}
                    continuation = _Need((item,), amount, task.ancestors, task.slot)
                    if amount < task.amount:
                        tail = (_Need(task.choices, task.amount - amount, task.ancestors, task.slot),) + rest
                    else:
                        tail = rest
                    for recipe, slots in options:
                        if not simulate_missing and any(not reachable.intersection(choices) for _, choices in slots):
                            continue
                        ingredients = tuple(_Need(choices, 1, nested, slot) for slot, choices in slots)
                        yield _State(ingredients + (_Craft(item, recipe["output"], len(slots)), continuation) + tail,
                                     pack, pulled, crafts, placed, missing)
                elif simulate_missing:
                    updated = pack.copy()
                    updated[item] += amount
                    short = missing.copy()
                    short[item] += amount
                    yield _State((task,) + rest, updated, pulled, crafts, placed, short)
                else:
                    rejected("missing_" + item.removeprefix("minecraft:"), {item: amount})

        stack = [iter((_State(tuple(needs), counts, Counter()),))]
        # Placement history does not affect feasibility. Equivalent ways to
        # reach the same inventory, pending work and reserve state share a search.
        visited = set()
        for _ in range(max_steps):
            while stack and (state := next(stack[-1], None)) is None:
                stack.pop()
            if not stack:
                break
            if not state.remaining:
                return state, None
            reserve_used = frozenset(item for _, cells, _ in state.crafts for item, _ in cells if item in reserves)
            key = (state.remaining, frozenset((+state.pack).items()),
                   tuple(sorted(state.pulled.items())), len(state.crafts), reserve_used)
            if key not in visited:
                visited.add(key)
                stack.append(expand(state))
        else:
            return None, PlanningError("planning_limit")
        return None, failure or PlanningError("no_crafting_plan")

    result, failure = search(False)
    if result is None:
        if diagnose_missing:
            simulated, _ = search(True)
            if simulated and simulated.missing:
                item = next(iter(simulated.missing))
                raise PlanningError("missing_" + item.removeprefix("minecraft:"), simulated.missing)
        raise failure
    if pulls is not None:
        pulls.update(result.pulled)
    return [(item, list(cells), output) for item, cells, output in result.crafts]
