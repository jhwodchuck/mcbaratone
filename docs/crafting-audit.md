# Shared crafting catalog and coverage audit

Bridge 1.0.46 reports `shared_crafting_v1` and `crafting_catalog_outputs`
through `get_version`. The latter counts distinct output identifiers loaded
from the packaged catalog, excluding alternative grids for the same item.
A successful read verifies catalog loading. Confirm actual crafting by
checking the ingredient and output changes after a bounded request.

Minecraft Java 26.2 has 1,585 recipe definitions in the versioned data used here.
[The coverage ledger](crafting-coverage.csv) lists each recipe ID, type, output
when specified, yield, and disposition. Coverage means the engine has a grid
definition. It does not establish that a live server permits the recipe, or
that automation can acquire every ingredient.

| Classification | Recipes | Handling |
| --- | ---: | --- |
| Primary | 912 | One default grid per output |
| Variant | 127 | Additional grids, each with its own yield |
| Component-specific | 17 | Suspicious stews require effect-aware selection |
| Special | 64 | Dynamic crafting, including dyes, maps, fireworks and transmutation |
| Workstation | 465 | Separate processing such as smelting, smithing and stonecutting |

The controller and Fabric JAR both package the same [catalog](../src/baritone_client/common/crafting_recipes.json).
Grid cells are exact item IDs, pipe-separated alternatives expanded from tags,
or empty. Grids use four or nine cells. The controller maps both to table
slots. The bridge can also use the player grid for four-cell recipes.
The first feasible variant wins. Workflows retain their own budgets, reserves,
and allowed targets. A catalog entry alone does not authorize gathering or spending.
Server-specific recipes and modified data packs may differ. Live recipe-book
displays are partial observations and cannot replace a complete data export.

For example, six birch planks make two batches of six birch slabs. One
composter consumes seven wooden slabs and leaves five. With one slab already
carried, only one batch is needed. Other wooden slab types may be combined.
Three oak planks cannot satisfy a request for birch slabs.

## Refresh and verify

The input is the [26.2 data export](https://github.com/misode/mcmeta/tree/ac0090e86df5d08eec78a51e2c217afec1e54f71)
from misode/mcmeta, derived from Minecraft game data. Rebuild both artifacts
when updating the Minecraft version in bridge/gradle.properties. To verify the
current checkout, run the following from the repository root. Omit --check to regenerate.

```sh
git clone --depth 1 --branch 26.2-data-json https://github.com/misode/mcmeta.git ../mcmeta-26.2
python scripts/generate_crafting_catalog.py ../mcmeta-26.2/data/minecraft --check
python -m pytest -q tests/test_crafting_catalog.py
```

## Before consolidation at e66e497

### Catalogs and consumers

| Source | Role and limitations |
| --- | --- |
| `common/inventory.py` `_MANUAL_GRID_RECIPES` | Python manual placements and yields, including generated wood/tool families and shared `COPPER_RECIPES`. One-based grid positions. `craft` routes explicit progression recipes directly to manual crafting, except sticks. |
| `automator/resource_manager.py` `DEFAULT_RECIPES` | Planning quantities and yields, without shapes. `initialize_recipes` merges up to 2,000 unlocked displays, takes the first choice per slot and keeps the first output/default. Alternatives and shape are lost. |
| `common/resources.py` | Resource acquisition and craft handlers, including generated handlers for manual recipes. A planning entry alone does not guarantee a handler or available ingredients. |
| `CraftCommandHandler` and `AdvancedCraftCommandHandler` | Separate hardcoded Java switches with differing coverage. Both accept `any_log` for every named plank output. Verify the resulting item before collection. |
| `AutoCraftCommandHandler` | Another small hardcoded map. Its discovery endpoint does not make it a general recipe engine. |
| `RecipeCommandHandler` | Read-only unlocked crafting displays, with output ID, display ID, shape dimensions and slot alternatives. Filtering uses output ID. Coverage depends on recipe book unlocks. |
| `PlaceRecipeCommandHandler` and `common/recipe_bridge.py` | Caller supplies placements and expected output. Python chunks requests and refuses fallback after partial completion or a timeout. |
| `automator/machine_materials.py`, `station_provision.py`, `crafter_machine.py` | Additional bounded machine provisioning and crafter recipes. These need independent coverage checks when grids change. |
| `common/utility_recipes.py` | Explicit workstation jobs with live preview and output checks. Station operations are not ordinary crafting recipes. |

### Gaps and risks at e66e497

* The planning defaults contain `minecraft:bed`, which is not a concrete
  item. Named plank defaults accept `#logs`, allowing an unrelated wood family
  to satisfy planning. Both Java hardcoded plank switches have the same
  family ambiguity. Map each output to its own valid ingredient alternatives.
* Java `craft` increments the reported count after scheduling a result click,
  without confirming the actual result or inventory transfer. The advanced
  handler's `takeCraftingResult` also returns success after scheduling a click.
  Replace optimistic success with observed output and transfer evidence.
* The Python legacy craft route can dispatch `craft`, wait, then dispatch
  `auto_craft` after an exception or missing inventory evidence. A timeout may
  leave the first mutation in flight. Reconcile before retrying. The bounded
  `place_recipe` wrapper already treats a timeout as uncertain.
* Recipe discovery excludes locked displays and non-crafting displays and
  truncates at the limit. A missing display is insufficient evidence that a
  recipe does not exist. Preserve display IDs, dimensions, alternatives and
  yields when planning. Special recipes and components need separate handling.
* Shared grids are duplicated across the Python manual map, machine grids,
  Java switches and the auto-craft map. Audit all copies when changing a
  recipe. The planner's generic counts cannot verify arrangement or output
  components. Keep the live preview check for workstation jobs.

### Reproduce

From the repository root, inspect the immutable snapshot with

```sh
git rev-parse e66e497
git grep -n -E 'DEFAULT_RECIPES|_MANUAL_GRID_RECIPES|COPPER_RECIPES|GRID =' e66e497 -- src
git grep -n -E 'getRecipeDefinition|recipes.put|any_log' e66e497 -- bridge/src/main/java
git show e66e497:src/baritone_client/automator/resource_manager.py
git show e66e497:bridge/src/main/java/com/minecraftbot/baritone/RecipeCommandHandler.java
git show e66e497:src/baritone_client/common/recipe_bridge.py
```

Compare output IDs, yields, ingredient alternatives and grid positions across
catalogs. Test with public-safe fixtures offline, including wrong wood family,
missing preview, partial completion and timeout. Live verification requires
separate authorization for the exact world and driver.

## Integration notes

PR #182 moved composter provisioning to the bounded machine planner after
the initial audit. This change keeps that route. The planner resolves grid
cells from the catalog, reserves finished components, simulates withdrawals
and intermediate batches, and checks inventory after each operation.
The dedicated redstone crafter still accepts only its three approved feed
products. The catalog supplies their nine-cell recipes.

The Java commands `craft`, `auto_craft` and `craft_advanced` share the
placement and collection executor. The first two request additional output.
Python plans intermediate steps. Each Java command executes a direct recipe.
The optimizer estimates direct costs and returns `needs_python_plan` when
the available inputs cannot meet the requested amount directly.
The legacy queue records requests and does not launch them. Python uses
`place_recipe` for resolved table grids with a click fallback for safe failures.
A partial batch or uncertain collection must stop the operation before retry.

## Controller entry points

Use `baritone_client.common.crafting` for new callers.

| Call | Meaning |
| --- | --- |
| `check(client, item, count)` | Estimate whether carried quantities can produce additional output. Menu access, stack eligibility and server acceptance require execution. |
| `craft(client, item, count)` | Produce additional output using the existing progression preparation rules. |
| `ensure(client, item, quantity)` | Reach an absolute inventory target. By default, use carried supplies and an accessible table or the player grid. |
| `run_station(client, station, action=..., **kwargs)` | Dispatch an allowed operation to the station driver with its existing evidence checks and return type. |

The bounded planner accounts for alternate inputs, batch yields and shared
stock within a request. Resource estimates, machine supply and grid execution
apply their own allowed intermediate recipes and reserve policies. Managed
storage requires automation state. Gathering is opt-in for `ensure`.
Planning does not lock items against other jobs.

The production grid and furnace drivers work without the test harness.
Native recipe-book placement requires an exact eligible recipe and a clean
menu. The bridge reports `plain_for_crafting` for ordinary ingredients,
including unstackable items. Discard checks still use `plain_for_feed`.

Run `python -m pytest -q tests/test_crafting_simulation.py tests/test_crafting_service.py`
for all 1,039 catalog grids and the controller regressions. These simulations
check planning and placement data offline. Live validation still requires a
compatible bridge, a server and a controlled inventory.

The production report groups `craft_outcome` events by source and item.
Review success rates, surplus and failures by phase. Observed input decreases
on failed attempts may include partial output. Missing evidence counts as
unknown loss.
