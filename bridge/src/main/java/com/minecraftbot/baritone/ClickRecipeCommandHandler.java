package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;
import net.minecraft.world.inventory.AbstractCraftingMenu;
import net.minecraft.world.item.crafting.display.SlotDisplayContext;

/** Request one recipe-book placement. Taking the result is a separate action. */
public class ClickRecipeCommandHandler extends AbstractBaseCommandHandler {
    @Override
    public String getCommandName() { return "click_recipe"; }

    @Override
    public CompletableFuture<CommandResult> handle(JsonObject params, Minecraft client, IBaritone baritone, Socket socket) {
        int sync = SelectEnchantmentCommandHandler.integer(params, "sync_id");
        int id = SelectEnchantmentCommandHandler.integer(params, "display_id");
        if (sync < 0 || id < 0 || !params.has("recipe"))
            return CompletableFuture.completedFuture(CommandResult.error("Require sync_id, display_id and recipe output id"));
        String expected = params.get("recipe").getAsString();
        AbstractCraftingMenu[] active = {null};
        return ObservedMutation.run(client::execute, () -> client.level.getGameTime(), () -> {
            if (client.player == null || client.gameMode == null || client.getConnection() == null
                    || !(client.player.containerMenu instanceof AbstractCraftingMenu menu)
                    || menu.containerId != sync || !menu.getCarried().isEmpty()
                    || menu.getResultSlot().hasItem() || menu.getInputGridSlots().stream().anyMatch(slot -> slot.hasItem()))
                return CommandResult.error("Expected current empty crafting grid and cursor");
            var context = SlotDisplayContext.fromLevel(client.level);
            for (var group : client.player.getRecipeBook().getCollections()) {
                for (var entry : group.getRecipes()) {
                    if (entry.id().index() != id) continue;
                    var row = RecipeCommandHandler.describe(entry, context, expected);
                    if (row == null || expected.isBlank()
                            || (row.has("width") && (row.get("width").getAsInt() > menu.getGridWidth()
                            || row.get("height").getAsInt() > menu.getGridHeight()))
                            || row.getAsJsonArray("ingredients").size() > menu.getInputGridSlots().size())
                        return CommandResult.error("Recipe mismatch or grid too small");
                    active[0] = menu;
                    InventoryMutationLease.hold(client);
                    client.gameMode.handlePlaceRecipe(sync, entry.id(), false);
                    return CommandResult.success(row);
                }
            }
            return CommandResult.error("Crafting display unavailable");
        }, data -> {
            var menu = active[0];
            if (client.player.containerMenu != menu) throw new IllegalStateException("Crafting menu changed");
            var result = ContainerEvidence.item(menu.getResultSlot().getItem());
            data.add("result", result);
            return expected.equals(result.get("id").getAsString())
                && result.get("count").getAsInt() == data.get("yield").getAsInt();
        }, "clicked");
    }
}
