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
