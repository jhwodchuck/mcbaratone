# Combat policy and evidence

The controller uses one shared defense policy (`common/defense.py`) with
supervised execution in `common/combat.py`, `combat_melee.py`, and
`ranged_defense.py`. Navigation, foreground work, and ambient survival use
that policy rather than implementing separate combat engines. Combat actions
must preserve the physical input session's ownership and must not substitute
command dispatch for observed effects.

## Strategy and recovery

The policy assesses fresh player and entity observations, checks health,
armor, weapon readiness, distance, hostility, and incoming projectiles, then
chooses clear, alert, evade, engage, or recover. Escapes require a verified
postcondition. A repeated unsuccessful melee engagement with no
verified escape changes the subsequent defense decision to evasion; the
existing ranged and cornered-defense options remain available. It does not
weaken the critical-health or multiple-threat rules. A successful escape or
resolved target clears that failure memory. The shielded-blaze exception
uses the same failure memory and selects an eligible nearby blaze.

Defensive archery distinguishes released attacks from subsequently observed
target health loss, no progress, disappearance, and unknown evidence. A missing
target is not proof of a kill. Consecutive ineffective shots are bounded; the
normal escape policy remains available. Nether departure uses observed equipment
readiness rather than treating a carried, nearly exhausted shield as sufficient.

Combat is a foreground interruption, not an objective completion. A worker
must verify its position and task-specific postconditions before resuming.
Ownership and conservative fallback reduce accidental displacement; they do
not guarantee that every terrain, hostile group, or objective is safe.

## Offline report and validation

Run against a copied event journal and optional death blackboxes, with no client
connection:

```sh
python -m baritone_client.common.combat_report path/to/events.jsonl path/to/death_blackbox_example.jsonl
```

Use `--since` and `--until` for a Unix-time window in seconds. Include rotated
journals when needed. Retained event windows may contain incomplete encounters;
unknown evidence must remain unknown. The report separates encounter outcomes,
observed health changes, individual action outcomes, and open encounters.
A same-session recent open encounter can be associated with a death as a
heuristic, not proof of its cause. A target health decrease is observation,
not proof of damage attribution in a
multi-entity encounter. Death blackboxes are bounded historical windows, not
an exhaustive death ledger.

Use synthetic fixtures for offline regression scenarios. Live functional combat
acceptance requires a disposable, explicitly authorized test world; see the
[functional-test safety instructions](../tests/functional/README.md). Compare
verified survival, task resumptions, actual loot or objective progress, and
encounter outcomes before accepting a tactical change. Offline tests do not
establish a live combat win rate.

## Offhand tasks and shield measurements

Set `MCBARATONE_CONTEXT_OFFHAND=1` to let the controller borrow the
offhand for a single routine meal, a torch, or simple block placement
on a visible solid top face. Other placements use the existing main-hand
path. The player must be stationary and grounded in the Overworld with
at least 16 health and 12 hunger, no open menu, and a clear 12-block
snapshot. An empty offhand or a shield is eligible. Other held items
stay in place. The controller checks safety again after swapping.
A new threat during a held action may have to wait for release.

The controller locks input, verifies the exact stacks, checks the action's
effect and consumption of one item, then checks restoration of the previous
offhand and preservation of the main hand. A failed or ambiguous swap
does not trigger a second use. Check `offhand_action` in the event journal
or compact job history. Investigate `restored=false` before assuming the
shield is available. If a menu interrupts a return before the click, the safety
loop waits for idle controls and checks both stacks before returning the
shield. It never closes the menu or repeats a sent return click. On startup
it can reclaim a stranded plain routine stack only after recent failed
restoration evidence in the same run directory and with one unambiguous
durable shield. Disable borrowing by removing the setting.

For a local server, set `MCBARATONE_STATS_DIR` to the connected world's
readable `players/stats` directory. Leave it unset for remote servers
without access to the correct saves. The safety loop reads the current
player's statistics at most once per 30 seconds. It records a baseline
then reports changes to `minecraft:damage_blocked_by_shield` in
`shield_damage` at save granularity. A rollback or identity change
resets the baseline. Invalid or stale files interrupt continuity.

Run `python -m baritone_client.common.combat_report telemetry/job_history.jsonl`
from the controller run directory with the package installed. Include
rotated files for longer periods and the event journal for encounter
details. `shield_blocked_damage_points` sums measured changes in raw
damage points (two points per heart). It is null without a complete
measurement and zero for measured intervals with no increase.
Intervals crossing the start of a requested window are excluded.
A save can span several encounters. These values cannot identify
individual hits or determine how much health armor would have saved.
Shield holds and damage measurements are counted separately.

## Enderman hunting

The End expedition counts pearls in the pack before and after each hunt.
Scouting uses current surface blocks, clearance and block light. It stays in
the Overworld. The controller never opens a portal to find a hunting site.
A new site requires 29 suitable blocks for the step, pillar and 5 by 5 roof.
The builder can trim short grass on verified natural ground. It saves its
center and verifies the two blocks of headroom again before each fight.
The hunter watches from cover and provokes one visible Enderman at a time
on dry nights. It never follows a living target to collect loot.

A stalled hunter may descend a verified isolated pillar one supported step
at a time. This does not turn on general downward digging. A failed or
ambiguous descent must end the attempt before another movement command.

Run `python -m baritone_client.pearl_report telemetry --hours 24` in the
controller run directory. The report correlates `pearl_hunt_start`,
`pearl_hunt_action` and `pearl_hunt_end` by hunt ID. Inspect `pearl_shelter`
and `pearl_recovery` in job history for construction or descent refusals.
A sighting, an attack and a verified kill are separate from an inventory
gain. Unfinished attempts and unreadable final counts have no measured yield.
