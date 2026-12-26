package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;
import net.minecraft.network.protocol.game.ServerboundPlayerCommandPacket;

/** Follow the vanilla leave-bed action without closing unrelated menus. */
public class WakeUpCommandHandler extends AsyncCommandHandler {
    @Override
    public String getCommandName() {
        return "wake_up";
    }

    @Override
    public CompletableFuture<CommandResult> execute(
            JsonObject params, Minecraft client, IBaritone baritone, Socket clientSocket) {
        var player = client.player;
        return executeOnMainThread(client, () -> {
            if (player == null || player != client.player || player.connection == null) {
                return CommandResult.error("Player connection unavailable or changed");
            }
            boolean sleeping = player.isSleeping();
            if (sleeping) {
                player.connection.send(new ServerboundPlayerCommandPacket(
                    player, ServerboundPlayerCommandPacket.Action.STOP_SLEEPING));
            }
            JsonObject data = new JsonObject();
            data.addProperty("wake_requested", sleeping);
            return CommandResult.success(data);
        });
    }
}
