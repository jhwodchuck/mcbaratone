package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;

public class CraftCommandHandler implements CommandHandler {

    @Override
    public CompletableFuture<CommandResult> handle(
            JsonObject params, Minecraft client, IBaritone baritone, Socket clientSocket) {
        if (client.player == null || client.gameMode == null) {
            return CompletableFuture.completedFuture(CommandResult.error("Player not available"));
        }

        String item = params.has("recipe") ? params.get("recipe").getAsString()
                : params.has("item") ? params.get("item").getAsString()
                : params.has("recipe_id") ? params.get("recipe_id").getAsString() : "";
        if (item.isEmpty()) {
            return CompletableFuture.completedFuture(CommandResult.error("Missing recipe/item argument"));
        }

        int count = params.has("count") ? params.get("count").getAsInt()
                : params.has("quantity") ? params.get("quantity").getAsInt() : 1;
        return PlaceRecipeCommandHandler.craftKnownRecipe(client, item, count, "recipe");
    }

    @Override
    public String getCommandName() {
        return "craft";
    }
}
