package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.util.context.ContextMap;
import net.minecraft.world.item.crafting.display.*;

/** Read only unlocked crafting displays from the current client's recipe book. */
public class RecipeCommandHandler extends AsyncCommandHandler {
    @Override
    public String getCommandName() { return "get_recipes"; }

    static JsonObject describe(RecipeDisplayEntry entry, ContextMap context, String filter) {
        JsonObject row = new JsonObject();
        List<SlotDisplay> inputs;
        if (entry.display() instanceof ShapedCraftingRecipeDisplay shaped) {
            inputs = shaped.ingredients();
            row.addProperty("type", "minecraft:crafting_shaped");
            row.addProperty("width", shaped.width());
            row.addProperty("height", shaped.height());
        } else if (entry.display() instanceof ShapelessCraftingRecipeDisplay shapeless) {
            inputs = shapeless.ingredients();
            row.addProperty("type", "minecraft:crafting_shapeless");
        } else return null;
        var outputs = entry.resultItems(context);
        if (outputs.size() != 1 || outputs.getFirst().isEmpty()) return null;
        var result = outputs.getFirst();
        String id = BuiltInRegistries.ITEM.getKey(result.getItem()).toString();
        if (!filter.isEmpty() && !id.equals(filter)) return null;
        row.addProperty("id", id);
        row.addProperty("display_id", entry.id().index());
        row.addProperty("yield", result.getCount());
        JsonArray ingredients = new JsonArray();
        for (SlotDisplay input : inputs) {
            JsonArray choices = new JsonArray();
            for (var stack : input.resolveForStacks(context)) {
                if (!stack.isEmpty()) choices.add(BuiltInRegistries.ITEM.getKey(stack.getItem()).toString());
            }
            ingredients.add(choices);
        }
        row.add("ingredients", ingredients);
        return row;
    }

    @Override
    public CompletableFuture<CommandResult> execute(JsonObject params, Minecraft client, IBaritone baritone, Socket socket) {
        return executeOnMainThread(client, () -> {
            if (client.player == null || client.level == null) return CommandResult.error("No recipe book");
            int limit = params.has("limit") ? SelectEnchantmentCommandHandler.integer(params, "limit") : 250;
            if (limit < 1 || limit > 2000) return CommandResult.error("limit must be 1..2000");
            String filter = params.has("filter") ? params.get("filter").getAsString() : "";
            var context = SlotDisplayContext.fromLevel(client.level);
            JsonArray rows = new JsonArray();
            outer: for (var group : client.player.getRecipeBook().getCollections()) {
                for (var entry : group.getRecipes()) {
                    var row = describe(entry, context, filter);
                    if (row != null) rows.add(row);
                    if (rows.size() == limit) break outer;
                }
            }
            JsonObject result = new JsonObject();
            result.add("recipes", rows);
            result.addProperty("scope", "unlocked_crafting_displays");
            return CommandResult.success(result);
        });
    }
}
