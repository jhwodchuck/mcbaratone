# Architecture and evidence boundaries

## Components

### Python controller

The Python package owns planning, phase progression, survival gates,
checkpoint state, transport abstraction, and observed-effect verification.
Policies are separated from transport mechanics so the same controller logic
can be exercised with deterministic fakes.

#### Copper equipment

Routine upkeep compares ready ingots in the pack before each recipe. It
prefers copper when copper exceeds iron, reserves each ingredient once,
and keeps a usable metal sword and serviceable armour. Missing equipment
can use a bounded copper top-up at home. Catalog counts guide that trip.
Only a verified increase in carried ingots counts as a successful transfer.

Incidental mining stops seeking copper at 64 raw copper and ingots combined
across the pack and known nearby storage. The furnace bank processes copper
after iron, gold and food. A copper pickaxe can meet a stone requirement.
Iron-tier mining and armour checks still require their usual equipment.

#### Home works

Long-running production at home is a set of home works in
`automator/home_works.py`. Jobs either use a structure from a
`Blueprint` (`automator/blueprint.py`) or verify a designated machine site. The
scheduler asks `home_works` for all of them at once. Every blueprint's
footprint is recorded, and later builds keep clear of it.

- **Furnace bank:** smelts ore, food and copper left in it.
- **Farm plot:** a 9 x 9 wheat bed inside a flush cobblestone ring, with a
  lit post at each corner. It is surveyed and repaired daily, then the crop
  job harvests it.
- **Charcoal supply:** fells grown grove trees when stored fuel runs low
  and burns the logs to charcoal in the bank.
- **Composter:** turns surplus seeds, saplings and carrots into bone meal.

[Optional home machines](home-machines.md) add an observer-driven cane
harvester, a hopper-fed crafter, a charcoal XP kiln and verified collection
from an existing iron farm. Local settings grant permission on resume.
Checkpoints preserve machine progress with permission turned off.

The pen culls a full kind back to a breeding stock, so it keeps yielding
meat.

### Fabric bridge

The Java bridge runs inside the Minecraft client. It validates and dispatches
commands, publishes events, correlates responses with sequence numbers, and
records uncertain mutations. TCP, WebSocket, and MCP-facing integrations share
contracts without pretending their delivery behavior is identical.

### Dashboard

The React frontend presents controller and bridge observations. It is an
operational view, not an independent source of truth.

### Test layers

Offline tests cover state machines, contracts, retries, reconciliation, and
safety gates. Functional harnesses require an explicitly selected disposable
or read-only world. A bridge build proves compilation; a functional response
proves only the behavior that was actually observed.

## Evidence ladder

| Level | Evidence | What it proves |
| --- | --- | --- |
| 1 | Controller dispatch | The controller attempted an action |
| 2 | Bridge response | The bridge accepted or rejected it |
| 3 | Completion signal | The requested operation reached a terminal state |
| 4 | World observation | The expected block, inventory, position, entity, or health change occurred |
| 5 | Durable state | The verified result survived checkpointing, recovery, and later progression |

Higher levels include the lower context but cannot be inferred from them. A
successful response is therefore never reported as a durable gameplay result
without the corresponding observation.

## Unattended recovery evidence

Successful cycle counts and escaping nearby threats are activity, not resource
production. The work ledger credits observed output counters and positive
resource/equipment deltas. Per-kind zero-output streaks survive checkpoint
reloads and unrelated successful work. Repeated production attempts back off
up to fifteen minutes; emergency food, defense, and equipment retain their
normal admission rules.

Mine preparation retrieves local stored torches, fuel, and sticks before wood
gathering. Its charcoal fallback harvests one locally observed natural trunk
in daylight with protected travel and fresh inventory evidence. Rejected trees
cool down; available saplings are replanted and a home return is attempted.
A deep saved route stays intact when lighting prerequisites fail.
Food attempts also make a bounded protected return after zero output or a
failed expansion; a separate fresh XYZ/grounded check records the return.
Verified tunnel travel checkpoints the route periodically without crediting
production, and long returns have a bounded budget scaled to the checked path.
Mining preparation requires ten observed free slots, rather than merely the
mid-trip minimum. If local storage cannot make room, a daylight, threat-checked
batch may supply one chest in an observed empty interior house corner. The
chest and resulting free inventory space are verified independently; failed
preparation retries after a short delay without descending the saved mine.
Storage interaction clears only incidental ground cover; walls, floors and
workstations are preserved when they obstruct a container face.

These contracts require offline regression tests and live acceptance separately.
An unattended acceptance run must demonstrate net food reserve growth,
replenished equipment/resources, verified returns, and a new objective over a
full day without operator repair. Heartbeats and harvest-only loops cannot
establish that acceptance.

## Nether progression

A ready Nether departure takes priority over optional home construction.
When a missing helmet blocks departure, the scheduler checks mining and kit
work first, then allows bounded home production during otherwise idle holds.
A food shortage still permits farm construction, fuel and furnace work.
The next decision reassesses departure. Food recovery and defense still
take priority. If gold is
missing, the miner can prepare a durable pickaxe or take a gold trip below
the normal iron stock target. Daylight, survival, tool and retry checks still
apply. Portal entry from the Overworld requires a verified golden helmet.
A bot already in the Nether can return without meeting the departure thresholds.

At home, the controller tries to restock iron-tier tools, a bow, 32 arrows
and a water bucket using available materials. Missing End supplies do not
create additional Nether holds. A lower-tier backup cannot retire the last
iron-tier sword or pickaxe.

Run this offline against one controller's telemetry directory.

```sh
python -m baritone_client.nether_report path/to/telemetry
```

The report groups the retained job history by UTC day. Use `--utc-offset`
with an integer hour offset for a fixed local day boundary. The first and
last days can be partial. A hold counts a scheduler decision that explicitly
held the Nether phase. A selection can lead to several attempts when the
phase retries. Attempts count handler starts below six rods, hunts count
calls to the blaze search, and peak rods is the largest observed carried
count. Earlier history without execution events reports unknown values as
`null`. A hunt or a high inventory count alone cannot prove a safe return.

## Combat strategy and evidence

See [combat policy and evidence](combat.md) for shared defense, strategy
selection, verified outcomes, and offline encounter reporting.

## Uncertain mutations

Read operations may be retried within a bound. Mutating operations require
idempotency, correlation, or post-timeout reconciliation before any replay.
The mutation ledger and observed-effect helpers make that decision explicit.

## Public/private split

The public repository contains reproducible source, generic fixtures, and
test contracts. Environment-specific deployment and live-world state remain
outside the source tree. Private operations pin the exact public commit they
deploy rather than maintaining a divergent copy of the core.
