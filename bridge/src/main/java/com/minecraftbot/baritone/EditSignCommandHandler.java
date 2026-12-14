package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.minecraftbot.baritone.mixin.SignEditorAccess;
import java.net.Socket;
import java.util.Arrays;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.block.entity.SignBlockEntity;

/** Submit through the existing editor, then wait for the world's sign text. */
public final class EditSignCommandHandler extends AbstractBaseCommandHandler {
    @Override public String getCommandName() { return "edit_sign"; }

    static void describeEditor(Minecraft client, JsonObject data) {
        if (client.gui == null || !(client.gui.screen() instanceof SignEditorAccess editor)) return;
        var pos = editor.bridgeSign().getBlockPos();
        var sign = new JsonObject();
        sign.addProperty("x", pos.getX());
        sign.addProperty("y", pos.getY());
        sign.addProperty("z", pos.getZ());
        sign.addProperty("front", editor.bridgeFront());
        var lines = new JsonArray();
        for (String line : editor.bridgeDraft()) lines.add(line);
        sign.add("lines", lines);
        data.add("sign_editor", sign);
    }

    static String[] lines(JsonObject params, String key) {
        var value = params.get(key);
        if (value == null || !value.isJsonArray() || value.getAsJsonArray().size() != 4) return null;
        String[] lines = new String[4];
        for (int i = 0; i < 4; i++) {
            var line = value.getAsJsonArray().get(i);
            if (!line.isJsonPrimitive() || !line.getAsJsonPrimitive().isString()) return null;
            lines[i] = line.getAsString();
            if (lines[i].length() > 384 || lines[i].indexOf('\u00a7') >= 0
                    || lines[i].chars().anyMatch(Character::isISOControl)) return null;
        }
        return lines;
    }

    private static String[] visible(SignBlockEntity sign, boolean front, Minecraft client) {
        return Arrays.stream(sign.getText(front).getMessages(client.isTextFilteringEnabled()))
            .map(message -> message.getString()).toArray(String[]::new);
    }

    @Override public CompletableFuture<CommandResult> handle(
            JsonObject params, Minecraft client, IBaritone baritone, Socket socket) {
        String[] expected = lines(params, "expected_lines");
        String[] desired = lines(params, "lines");
        if (expected == null || desired == null || Arrays.equals(expected, desired)
                || !params.has("front") || !params.get("front").isJsonPrimitive()
                || !params.getAsJsonPrimitive("front").isBoolean()) {
            return CompletableFuture.completedFuture(CommandResult.error(
                "Require front, four expected_lines and four changed lines of plain text"));
        }
        for (String axis : new String[]{"x","y","z"}) {
            var v = params.get(axis);
            if (v == null || !v.isJsonPrimitive() || !v.getAsJsonPrimitive().isNumber()
                    || !v.toString().matches("-?[0-9]{1,8}"))
                return CompletableFuture.completedFuture(CommandResult.error("Require integer sign position"));
        }
        BlockPos pos = getBlockPos(params);
        boolean front = params.get("front").getAsBoolean();
        var level = client.level;
        return ObservedMutation.run(client::execute, () -> level.getGameTime(), () -> {
            if (level == null || client.level != level || client.player == null || client.getConnection() == null
                    || !(client.gui.screen() instanceof SignEditorAccess editor)
                    || !(level.getBlockEntity(pos) instanceof SignBlockEntity sign)
                    || sign != editor.bridgeSign() || sign.isRemoved() || sign.isWaxed()
                    || sign.playerIsTooFarAwayToEdit(client.player.getUUID())
                    || editor.bridgeFront() != front || !Arrays.equals(editor.bridgeDraft(), expected)
                    || !Arrays.equals(visible(sign, front, client), expected))
                return CommandResult.error("Sign editor, side, position or text changed");
            for (String line : desired) {
                if (client.font.width(line) > sign.getMaxTextLineWidth())
                    return CommandResult.error("Line is too wide for this sign");
            }
            System.arraycopy(desired, 0, editor.bridgeDraft(), 0, 4);
            client.gui.screen().onClose(); // Vanilla removed() sends the update exactly once.
            return CommandResult.success(new JsonObject());
        }, data -> client.level == level && level.getBlockEntity(pos) instanceof SignBlockEntity sign
            && !sign.isRemoved() && Arrays.equals(visible(sign, front, client), desired), "edited");
    }
}
