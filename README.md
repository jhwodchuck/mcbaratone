# mcbaratone

**A safety-gated autonomous Minecraft agent built around observable effects, resumable state, and explicit failure boundaries.**

[![CI](https://github.com/jhwodchuck/mcbaratone/actions/workflows/ci.yml/badge.svg)](https://github.com/jhwodchuck/mcbaratone/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)
[![Java 25](https://img.shields.io/badge/Java-25-ED8B00.svg)](bridge/gradle.properties)

`mcbaratone` combines a Python controller, a Java/Fabric bridge, MCP and JSON-RPC interfaces, checkpointed planning, and evidence-driven tests. Its long-term goal is a no-cheat agent that can begin in a real Survival world, establish a sustainable base, reach and defeat the Ender Dragon, and continue into construction and terraforming without player intervention.

The complete spawn-to-endgame mission is **not yet proven**. The repository deliberately distinguishes implemented behavior, offline contract proof, bridge compilation, and observed in-world acceptance.

## Why this project exists

Game automation makes distributed-systems failures unusually visible: a command can be accepted while the world never changes, a retry can duplicate an irreversible action, and a checkpoint can describe state that no longer exists. `mcbaratone` treats those as engineering problems rather than scripting edge cases.

The project emphasizes:

- observed postconditions instead of command-success claims;
- bounded retries and reconciliation for uncertain mutations;
- resumable phase and objective state;
- survival, identity, and world-safety gates;
- transport-independent command and event contracts;
- deterministic offline tests before any live-world exercise;
- telemetry that separates dispatch, bridge response, completion, world effect, and durable progress.

## Architecture

```mermaid
flowchart LR
    P[Checkpointed planner] --> C[Python controller]
    C --> S[Safety and survival gates]
    S --> T[Transport abstraction]
    T -->|TCP / WebSocket / MCP| B[Java Fabric bridge]
    B --> R[Baritone + Minecraft]
    R --> E[Events and observations]
    E --> V[Postcondition verification]
    V --> P
    V --> O[Telemetry and dashboard]
```

See [Architecture](docs/architecture.md) for the component and evidence boundaries.

## Repository map

| Path | Purpose |
| --- | --- |
| `src/baritone_client/` | Python transports, controller, state machines, safety logic, operations, MCP server, and HTTP API |
| `bridge/` | Java 25 Fabric bridge, command handlers, mutation ledger, event services, and bridge tests |
| `tests/` | Offline unit, contract, state-machine, recovery, and safety tests |
| `tests/functional/` | Explicitly selected live-world harnesses with destructive/read-only classifications |
| `dashboard/` | React/Vite operational dashboard frontend |
| `actions/` | Small reusable action facade |
| `scripts/operations/` | Bounded worker entry points retained as public examples |

## Verification snapshot

The publication candidate was validated on 12 September 2026:

- Python: **2,338 passed, 1 skipped** using the offline-default Pytest configuration;
- secrets: complete retained Git history scanned with Gitleaks 8.30.1, **0 findings**;
- history: **627 commits** retained after removing private operations material;
- live-world tests remain excluded from the default Pytest command.

CI repeats the Python suite on Linux and Windows, builds and tests the Java bridge, and lints/builds the dashboard.

## Quick start: offline development

```bash
python -m venv .venv
```

On Windows:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
```

On Linux or macOS:

```bash
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest -q
```

The default Pytest configuration excludes tests marked `live_readonly` and `live_mutating`.

## Build the bridge

See the [bridge guide](bridge/README.md), [command reference](bridge/COMMANDS.md)
and [brewing, enchanting and crafting examples](bridge/WORKSTATIONS.md).

The bridge targets Minecraft 26.2 and requires Java 25. Its pinned Baritone Fabric API dependency, exact upstream source reference, hash, and LGPL-3.0 notice are documented under [`bridge/libs/`](bridge/libs/README.md).

```powershell
Set-Location bridge
.\gradlew.bat --no-daemon --console=plain build
```

On Linux or macOS, use `./gradlew --no-daemon --console=plain build`.

The bridge has no authentication layer. Keep it on loopback or another explicitly trusted transport; do not expose it directly to the internet.

## Functional-test safety

Functional tests connect to Minecraft and are not interchangeable with offline tests. Some suites teleport players, grant items, alter blocks, or reset disposable worlds. Read the [functional test safety guide](tests/functional/README.md), list the available tests, and select one explicit test ID. Never run an unfiltered live suite against a valued world.

```powershell
.\.venv\Scripts\python.exe tests\functional\run_tests.py --list
```

## Public/private boundary

This public repository intentionally excludes deployment inventories, server addresses, current handoffs, world maps, checkpoints, telemetry captures, family-server configuration, and recovery state. Those are operational data, not source dependencies.

That boundary is part of the design: public core development should remain reproducible without access to a specific server or world.

## Status

Implemented and exercised offline:

- TCP, WebSocket, HTTP, and MCP-facing integration surfaces;
- checkpointed autonomous phases and adaptive scheduling;
- navigation, inventory, crafting, storage, combat, farming, and construction policies;
- postcondition verification and uncertain-mutation reconciliation;
- event correlation, mutation ledger, circuit breaker, and telemetry components;
- React dashboard and Java/Fabric bridge builds.

Still requiring end-to-end evidence:

- a complete organic no-cheat spawn-to-Ender-Dragon run;
- durable post-dragon construction and terraforming over long runtimes;
- recovery across every real-world crash and partial-mutation boundary.

## Lighting frequently used paths

The controller counts separate visits to observed Overworld blocks. Set
`MC_PATH_LIGHT_VISITS` to change the default of three visits. The player must
move at least four blocks away along one axis before another visit counts.
Idle samples and short steps back and forth count once. The world checkpoint
keeps the most recent 2,048 positions under `custom_data.path_traffic`.
Each row in `cells` stores x, y, z, visits and the next check time in Unix seconds.

At a safe stop between jobs or on the way down a saved tunnel, the controller
checks a qualifying adjacent tile. It estimates coverage by tracing up to six
open block faces from visible light sources. This estimate can miss distant
lights. It places a torch only on clear, supported ground, keeps four torches
for mining and reads the block back. Low stock requests a refill on the next
scheduled home lighting pass. The bot never takes a detour to light a path.
Return trips count toward visits but skip lighting work. Checks resume after
30 minutes for lit tiles or 90 seconds for a deferred attempt.

Look for `path_light_due` and `path_light_check` in the event log. A mining
summary includes `torches_placed` and a breakdown in `path_light_checks`.

## Diagnosing a stalled mining trip

In `telemetry/job_history.jsonl`, join records by `attempt_id`. Read the
`scheduler_decision` gates first. A mining job can stop during preparation
before any navigation. Check `mining_capacity` for free pack slots, required
slots, eligible spare picks and the number of slots per repeated item ID.
The `items` values here count occupied slots, not individual items.
Transfer free-space readings refer to the container. Check `mining_trip`
for movement, ore blocks, raw counts and return status before claiming yield.

When short of ten pack slots, the controller can store plain duplicate
stone picks while keeping a usable iron pick and the best stone backup.
Leftover fencing can be banked. A mining trip can also bank copper ingots
when a full iron reserve is carried. The controller rechecks actual room
after transfers. Repeated space refusals promote eligible unloading and
mining work. Recovering the same slots repeatedly earns no further progress
until a verified mining yield. Repeated optional chores back off.

A joined chest with unsafe footing on one side can be opened via a
verified partner. Failed home storage visits and failed category placements
are temporarily deferred. Wall work needs finished material or a batch of
four matching raw blocks. See [workstation policy](bridge/WORKSTATIONS.md)
for station supplies and placement.

## Home machines

The [home machine guide](docs/home-machines.md) covers the opt-in cane
harvester, hopper-fed crafter, charcoal XP kiln and iron farm collection.
It includes site requirements and the evidence used to verify output.

## Yard and animal pen safety

Daylight maintenance samples actual block light at the surface, around
the pen and under raised paving. The bot can replace a torch from a
verified stand. Check `yard_light` for dark or unobserved spots and
`yard_breach` for the position and depth of a suspected opening. Each
pass samples part of the yard. An empty sample cannot certify the base.

Before descending to a completed pen the bot checks the floor, elevated
railings and return steps. It can restore a supported gate or a small
reachable floor gap. A deep crater or missing approach needs structural
repair before the herd can be tended safely.

## Villager trading for Ender pearls

After an empty hunting watch, the End preparation phase can visit known
villages in daylight, sell surplus goods, level a cleric and buy missing
pearls. The [trading guide](docs/villager-trading.md) explains the price
limits, lit workstation bays, travel checks, receipts and recovery.

## License and trademarks

First-party source is available under the [MIT License](LICENSE). Bundled third-party components retain their own licenses; see [Third-party notices](THIRD_PARTY_NOTICES.md).

Minecraft is a trademark of Microsoft. Baritone is an independent open-source project. `mcbaratone` is not affiliated with or endorsed by Microsoft, Mojang Studios, or the Baritone maintainers.
