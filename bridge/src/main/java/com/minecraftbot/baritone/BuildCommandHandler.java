package com.minecraftbot.baritone;

import baritone.api.BaritoneAPI;
import baritone.api.IBaritone;
import baritone.api.schematic.ISchematic;
import baritone.api.schematic.IStaticSchematic;
import baritone.api.schematic.format.ISchematicFormat;
import baritone.api.selection.ISelection;
import baritone.api.utils.BetterBlockPos;
import com.google.gson.JsonObject;
import java.io.File;
import java.io.FileInputStream;
import java.net.Socket;
import java.util.Optional;
import net.minecraft.client.Minecraft;
import net.minecraft.core.Vec3i;

/**
 * Command handler for build operations: build, selection.
 */
public class BuildCommandHandler extends AbstractCommandHandler {

    private final File schematicDir;

    public BuildCommandHandler() {
        this.schematicDir = new File(Minecraft.getInstance().gameDirectory, "schematics");
    }

    @Override
    public String getCommandName() {
        return "build";
    }

    @Override
    protected CommandResult execute(JsonObject params, Minecraft client, IBaritone baritone, Socket clientSocket) {
        String action = params.has("action") ? params.get("action").getAsString() : "build";

        switch (action) {
            case "build":
                return handleBuild(params, baritone);
            case "status":
                return handleStatus(baritone);
            default:
                return CommandResult.error("Unknown build action: " + action);
        }
    }

    private CommandResult handleBuild(JsonObject params, IBaritone baritone) {
        if (!params.has("schematic")) {
            return CommandResult.error("Missing schematic parameter");
        }

        if (!params.has("x") || !params.has("y") || !params.has("z")) {
            return CommandResult.error("Missing coordinates (x, y, z)");
        }

        String name = params.get("schematic").getAsString();
        int x = params.get("x").getAsInt();
        int y = params.get("y").getAsInt();
        int z = params.get("z").getAsInt();

        File file = new File(schematicDir, name);
        if (!file.exists()) {
            return CommandResult.error("Schematic not found: " + name);
        }

        try {
            // Load schematic using Baritone API
            Optional<ISchematicFormat> format = BaritoneAPI.getProvider().getSchematicSystem().getByFile(file);
            if (format.isPresent()) {
                ISchematic schematic = format.get().parse(new FileInputStream(file));
                executeOnMainThread(Minecraft.getInstance(), () ->
                    baritone.getBuilderProcess().build(name, schematic, new Vec3i(x, y, z)));

                JsonObject data = new JsonObject();
                data.addProperty("started", true);
                data.addProperty("schematic", name);
                data.addProperty("x", x);
                data.addProperty("y", y);
                data.addProperty("z", z);
                return CommandResult.success(data);
            } else {
                return CommandResult.error("Unsupported schematic format for file: " + name);
            }
        } catch (Exception e) {
            logger.error("Error loading schematic", e);
            return CommandResult.error("Failed to load schematic: " + e.getMessage());
        }
    }

    @Override
    public java.util.concurrent.CompletableFuture<CommandResult> handle(
            JsonObject params, Minecraft client, IBaritone baritone, Socket socket) {
        String action = params.has("action") ? params.get("action").getAsString() : "build";
        if (!java.util.Set.of("set", "clear", "expand", "contract", "shift").contains(action))
            return super.handle(params, client, baritone, socket);
        return executeOnMainThread(client, () -> {
            if (client == null || client.player == null || baritone == null)
                return CommandResult.error("Selection requires player and Baritone");
            if ("set".equals(action)) {
                handleSelectionSet(params, baritone);
            } else if ("clear".equals(action)) {
                baritone.getSelectionManager().removeAllSelections();
            } else {
                if (baritone.getSelectionManager().getSelections().length == 0)
                    return CommandResult.error("No selection to modify");
                handleSelectionModify(params, baritone, action);
            }
            JsonObject data = new JsonObject();
            data.addProperty("set".equals(action) ? "set" : "updated", true);
            data.addProperty("action", action);
            return CommandResult.success(data);
        });
    }

    private void handleSelectionSet(JsonObject params, IBaritone baritone) {
        int x1 = params.get("x1").getAsInt();
        int y1 = params.get("y1").getAsInt();
        int z1 = params.get("z1").getAsInt();
        int x2 = params.get("x2").getAsInt();
        int y2 = params.get("y2").getAsInt();
        int z2 = params.get("z2").getAsInt();

        baritone.getSelectionManager().removeAllSelections();
        baritone.getSelectionManager().addSelection(
            new BetterBlockPos(x1, y1, z1),
            new BetterBlockPos(x2, y2, z2)
        );
    }

    private void handleSelectionModify(JsonObject params, IBaritone baritone, String action) {
        ISelection[] sels = baritone.getSelectionManager().getSelections();
        if (sels.length == 0) {
            return;
        }

        ISelection sel = sels[0]; // operate on first
        var direction = net.minecraft.core.Direction.valueOf(params.get("direction").getAsString().toUpperCase());
        int blocks = params.get("blocks").getAsInt();

        if ("expand".equals(action)) {
            baritone.getSelectionManager().expand(sel, direction, blocks);
        } else if ("contract".equals(action)) {
            baritone.getSelectionManager().contract(sel, direction, blocks);
        } else if ("shift".equals(action)) {
            baritone.getSelectionManager().shift(sel, direction, blocks);
        }
    }

    private CommandResult handleStatus(IBaritone baritone) {
        JsonObject data = new JsonObject();
        data.addProperty("is_building", baritone.getBuilderProcess().isActive());
        data.addProperty("selection_count", baritone.getSelectionManager().getSelections().length);
        
        ISelection[] selections = baritone.getSelectionManager().getSelections();
        if (selections.length > 0) {
            ISelection sel = selections[0];
            JsonObject selection = new JsonObject();
            selection.addProperty("minX", sel.min().getX());
            selection.addProperty("minY", sel.min().getY());
            selection.addProperty("minZ", sel.min().getZ());
            selection.addProperty("maxX", sel.max().getX());
            selection.addProperty("maxY", sel.max().getY());
            selection.addProperty("maxZ", sel.max().getZ());
            data.add("current_selection", selection);
        }
        
        return CommandResult.success(data);
    }
}