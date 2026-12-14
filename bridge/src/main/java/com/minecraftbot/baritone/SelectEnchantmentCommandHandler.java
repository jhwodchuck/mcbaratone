package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;
import net.minecraft.world.inventory.EnchantmentMenu;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;

/** One survival offer per command. Never choose a substitute or retry a spend. */
public final class SelectEnchantmentCommandHandler extends AbstractBaseCommandHandler {
    @Override
    public String getCommandName() { return "select_enchantment"; }

    static int integer(JsonObject params, String name) {
        var value = params.get(name);
        if (value == null || !value.isJsonPrimitive() || !value.getAsJsonPrimitive().isNumber()
                || !value.toString().matches("[0-9]{1,9}")) return -1;
        return value.getAsInt();
    }

    static boolean resultMatches(ItemStack input, JsonObject output, JsonObject offer) {
        boolean book = input.getItem() == Items.BOOK;
        String expected = book ? "minecraft:enchanted_book" : ContainerEvidence.item(input).get("id").getAsString();
        if (output.get("count").getAsInt() != 1 || !expected.equals(output.get("id").getAsString())) return false;
        for (var entry : output.getAsJsonArray(book ? "stored_enchantments" : "enchantments")) {
            var value = entry.getAsJsonObject();
            if (value.get("id").equals(offer.get("clue")) && value.get("level").equals(offer.get("clue_level")))
                return true;
        }
        return false;
    }

    @Override
    public CompletableFuture<CommandResult> handle(JsonObject params, Minecraft client, IBaritone baritone, Socket socket) {
        int index = integer(params, "index");
        int sync = integer(params, "sync_id");
        if (index < 0 || index > 2 || sync <= 0 || !params.has("workstation_token"))
            return CompletableFuture.completedFuture(CommandResult.error("Require index 0..2, positive sync_id and workstation_token"));

        class Attempt {
            EnchantmentMenu table;
            ItemStack input;
            JsonObject offer;
            int lapis;
            int level;

            CommandResult dispatch() {
                if (client.player == null || client.gameMode == null || client.getConnection() == null
                        || !(client.player.containerMenu instanceof EnchantmentMenu menu)
                        || menu.containerId != sync || !WorkstationEvidence.matches(menu, params))
                    return CommandResult.error("Stale enchanting screen; no selection dispatched");
                table = menu;
                offer = WorkstationEvidence.enchanting(menu, client.player).getAsJsonArray("offers")
                    .get(index).getAsJsonObject();
                if (!offer.get("available").getAsBoolean() || !menu.stillValid(client.player))
                    return CommandResult.error("Offer unavailable; check item, cursor, lapis and level");
                input = menu.getSlot(0).getItem().copy();
                lapis = menu.getGoldCount();
                level = client.player.experienceLevel;
                JsonObject data = new JsonObject();
                data.addProperty("sync_id", sync);
                data.add("offer", offer);
                data.add("before", ContainerEvidence.item(input));
                data.addProperty("lapis_before", lapis);
                data.addProperty("level_before", level);
                InventoryMutationLease.hold(client);
                client.gameMode.handleInventoryButtonClick(sync, index);
                return CommandResult.success(data);
            }

            boolean observe(JsonObject data) {
                if (client.player == null || client.player.containerMenu != table)
                    throw new IllegalStateException("Enchanting menu changed");
                JsonObject output = ContainerEvidence.item(table.getSlot(0).getItem());
                data.add("after", output);
                data.addProperty("lapis_after", table.getGoldCount());
                data.addProperty("level_after", client.player.experienceLevel);
                return table.getCarried().isEmpty() && table.getGoldCount() == lapis - index - 1
                    && client.player.experienceLevel == level - index - 1 && resultMatches(input, output, offer);
            }
        }
        Attempt attempt = new Attempt();
        return ObservedMutation.run(client::execute, () -> client.level.getGameTime(),
            attempt::dispatch, attempt::observe, "enchanted");
    }
}
