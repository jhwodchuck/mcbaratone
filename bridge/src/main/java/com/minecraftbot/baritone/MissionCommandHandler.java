package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import net.minecraft.client.Minecraft;

/**
 * Command handler for mission-related commands.
 * Mission commands are typically handled by the MissionController,
 * but this handler provides a centralized interface.
 */
public class MissionCommandHandler extends AbstractCommandHandler {

    @Override
    public String getCommandName() {
        return "mission";
    }

    @Override
    protected CommandResult execute(JsonObject params, Minecraft client, IBaritone baritone, Socket clientSocket) {
        return CommandResult.error("Mission controller unavailable or unsupported mission action");
    }
}
