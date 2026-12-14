# Baritone API Bridge

This Fabric client mod connects a controller to Minecraft 26.2 and Baritone.
Use the [command reference](COMMANDS.md) to find a route and the
[workstation guide](WORKSTATIONS.md) for brewing, enchanting and crafting.
See [utility blocks](UTILITY_BLOCKS.md) for precise interaction, menu controls
and storage, and [utility jobs](UTILITY_JOBS.md) for opt-in controller workflows.
The Python helpers in this repository use the TCP contract below.

## Prerequisites

1. **JDK 25**: Required for the configured Minecraft 26.2 compilation target
2. **Fabric API**: Minecraft modding framework
3. **Baritone API JAR**: The pinned compatibility JAR is tracked at
   `libs/baritone-api-fabric-1.15.0-9-gd93f1582.jar`
   - Upstream Baritone commit: `d93f1582`
   - Target: Minecraft 26.2; license: LGPL-3.0
   - SHA-256: `86d06fce44e8c2da1a46eb44fb7d934fe3712ce63738ecd5be5c68f03f71a9cf`
   - See [`libs/README.md`](libs/README.md) for provenance and update procedure

## Building

Open a terminal in the `bridge/` directory:

### Windows
```powershell
.\gradlew.bat --no-daemon --console=plain build
```

### Linux/Mac
```bash
./gradlew --no-daemon --console=plain build
```

The built JAR will be in `build/libs/baritone-api-bridge-1.0.45.jar`.

## Installation and identification

Use the normal mod JAR in the intended Fabric client's mods folder with the
compatible Fabric API and Baritone runtime. Keep one bridge version installed.
Loading a replacement requires restarting that game client. A Python restart
does not load a JAR. Coordinate with the world owner before deployment.

The TCP listener defaults to port 5555. Set the JVM property
`-Dbaritone.bridge.port=5556` to choose another port (1 through 65535).
The listener binds on all interfaces and does not authenticate commands.
Restrict access to trusted controllers before starting. Assign one writer
per client and a distinct port to each instance.

Compare the installed file's SHA-256 with the build and query `get_version`.
Check the running identity, digest and required `capabilities` flags.
`registered_handlers` lists factory routes. Mission-controller and debug
routes are handled separately. A flag establishes protocol support only.
Check actual world and menu state before acting.

## TCP wire envelope

Write one UTF-8 JSON object per line. Use a unique ID for each new request.

```json
{"id":"probe-1","request_seq":1,"command":"get_version","params":{}}
```

Match responses using `id` and echoed `request_seq`. The bridge assigns
`seq` and a timestamp. Read `data` on `status: "ok"` and inspect `error`
and any `error_code` on failure. Python TCP dispatch normally unwraps data.
Other transports can differ in how they deliver events.

Poll `get_events` with `after_seq` starting at 0 and advance the cursor
after processing the returned events. The default limit is 250. Omitting
the cursor drains the legacy buffer. After a client restart, refresh identity,
state, menu, recipe IDs and event cursor.

### Mutation safety

The in-memory request ledger covers `place_block`, `place_fire`, `use_bucket`,
`smelt_items`, `inventory_click`, `interact_block`, `click_recipe`,
`select_enchantment`, `workstation_action`, `minecart_rider` and `edit_sign`. It compares the ID and request contents within the
running process (up to 4096 entries, ten-minute window). Never rely on it
across a restart. A disconnect or timeout can follow a successful action.
Read the result in the world or menu before deciding what remains to do.
A sequence cannot undo every action. Mission checkpoints are in memory.

### Lighting and item evidence

From 1.0.41, `get_block` reports `block_light` (0–15) for loaded positions,
including air, when the client has block-light data. Each non-air voxel in
`get_view` follows the same rule. Missing light data means unknown. Skylight
is excluded. For a floor survey, query the air directly above the floor.

`get_screen` includes `cursor_empty` for the current menu. Serialized item
stacks include `plain_for_repair`. The flag is true only for a single
damageable item whose components match a new stack of that item with the
same damage. Clients should require explicit positive evidence before
combining gear and independently verify the result.

## Schematic transfer

Use matching client and bridge versions with `explicit_schematic_commit_v1`.
On one connection, send `schematic_init` with a new file name and byte size,
then ordered `schematic_chunk` requests with the same name and base64 data.
Check progress before continuing. Send `schematic_commit` with the name and
the original file's lowercase hex SHA-256. The digest is optional on the wire.
The bridge checks size and any supplied digest before publishing. Check
`saved`. An existing target is never intentionally replaced. Use
`upload_cancel` on the owning connection to abandon a partial upload.
After a lost response inspect progress and the destination before resuming.
Uploading does not start a build.

## Verification and troubleshooting

The Gradle build runs Java tests. From the repository root run
`python -m pytest -q tests/test_workstation_bridge.py` to check Python
behavior and command coverage. For connection failures verify the client log,
listener port and mod versions. For unsupported commands check the loaded
digest and capability flags. For stale menu errors refresh the screen and
reconcile the cursor and resources. See the workstation guide for separate
in-game acceptance checks. Offline tests do not exercise a running server.
