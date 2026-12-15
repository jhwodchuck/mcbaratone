package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;

public class AutoCraftCommandHandler extends AsyncCommandHandler {

    private record QueueEntry(String item, int quantity) {}

    private final List<QueueEntry> queue = new ArrayList<>();

    @Override
    public String getCommandName() {
        return "auto_craft";
    }

    @Override
    public CompletableFuture<CommandResult> execute(
            JsonObject params, Minecraft client, IBaritone baritone, Socket clientSocket) {
        String action = params.has("action") ? params.get("action").getAsString() : "craft";
        return switch (action) {
            case "craft" -> craft(params, client);
            case "queue" -> CompletableFuture.completedFuture(enqueue(params));
            case "status" -> CompletableFuture.completedFuture(status());
            case "clear" -> CompletableFuture.completedFuture(clear());
            case "discover" -> executeOnMainThread(client, () -> discover(client));
            case "optimize" -> executeOnMainThread(client, () -> optimize(params, client));
            default -> CompletableFuture.completedFuture(CommandResult.error("Unknown action: " + action));
        };
    }

    private CompletableFuture<CommandResult> craft(JsonObject params, Minecraft client) {
        String item = params.has("item") ? params.get("item").getAsString() : "";
        if (item.isEmpty() && params.has("recipe_id")) {
            item = params.get("recipe_id").getAsString();
        }
        if (item.isEmpty()) {
            return CompletableFuture.completedFuture(CommandResult.error("Missing item or recipe_id"));
        }
        return PlaceRecipeCommandHandler.craftKnownRecipe(client, item, quantity(params), "item");
    }

    private synchronized CommandResult enqueue(JsonObject params) {
        String item = params.has("item") ? params.get("item").getAsString() : "";
        if (item.isEmpty()) {
            return CommandResult.error("Missing item for queue");
        }
        CraftingRecipes.Recipe recipe = CraftingRecipes.get(item);
        if (recipe == null) {
            return CommandResult.error("Unknown recipe: " + CraftingRecipes.normalize(item));
        }
        int quantity = quantity(params);
        if (quantity <= 0) {
            return CommandResult.error("Crafting quantity must be positive");
        }

        queue.add(new QueueEntry(recipe.item(), quantity));
        JsonObject data = new JsonObject();
        data.addProperty("queued", true);
        data.addProperty("item", recipe.item());
        data.addProperty("quantity", quantity);
        data.addProperty("queue_size", queue.size());
        return CommandResult.success(data);
    }

    private synchronized CommandResult status() {
        JsonObject data = new JsonObject();
        data.addProperty("is_processing", false);
        JsonArray entries = new JsonArray();
        for (QueueEntry entry : queue) {
            JsonObject item = new JsonObject();
            item.addProperty("item", entry.item());
            item.addProperty("quantity", entry.quantity());
            item.addProperty("completed", 0);
            item.addProperty("status", "pending");
            entries.add(item);
        }
        data.add("queue", entries);
        data.addProperty("queue_size", queue.size());
        return CommandResult.success(data);
    }

    private synchronized CommandResult clear() {
        JsonObject data = new JsonObject();
        data.addProperty("cleared", true);
        data.addProperty("items_cleared", queue.size());
        queue.clear();
        return CommandResult.success(data);
    }

    private CommandResult discover(Minecraft client) {
        if (client.player == null) {
            return CommandResult.error("Player not available");
        }

        Map<String, Integer> inventory = PlaceRecipeCommandHandler.craftingInventory(client);
        JsonArray recipes = new JsonArray();
        for (var recipe : CraftingRecipes.all().values()) {
            var selection = recipe.select(inventory, true);
            if (selection != null) {
                JsonObject discovered = new JsonObject();
                discovered.addProperty("item", recipe.item());
                discovered.addProperty("output_count", selection.variant().output());
                discovered.addProperty("requires_table", selection.variant().requiresTable());
                recipes.add(discovered);
            }
        }

        JsonObject data = new JsonObject();
        data.add("discovered_recipes", recipes);
        return CommandResult.success(data);
    }

    private CommandResult optimize(JsonObject params, Minecraft client) {
        String target = params.has("target") ? params.get("target").getAsString() : "";
        if (target.isEmpty()) {
            return CommandResult.error("Missing target item");
        }
        int quantity = quantity(params);
        if (quantity <= 0 || quantity > 1000) {
            return CommandResult.error("Crafting quantity must be between 1 and 1000");
        }
        if (client.player == null) {
            return CommandResult.error("Player not available");
        }
        target = CraftingRecipes.normalize(target);
        Map<String, Integer> inventory = PlaceRecipeCommandHandler.craftingInventory(client);
        int needed = Math.max(0, quantity - inventory.getOrDefault(target, 0));
        CraftingRecipes.Recipe recipe = CraftingRecipes.get(target);
        JsonObject data = new JsonObject();
        if (recipe == null) {
            return CommandResult.error("Could not create crafting plan");
        }

        var cost = directCost(recipe, needed, inventory);
        JsonArray steps = new JsonArray();
        int totalCost = 0;
        if (cost == null) {
            // Use the same dependency plan as craft_advanced without issuing clicks.
            var plan = new ArrayList<AdvancedCraftCommandHandler.Step>();
            try {
                AdvancedCraftCommandHandler.plan(target, needed, new HashMap<>(inventory),
                        plan, new java.util.HashSet<>());
            } catch (IllegalArgumentException | IllegalStateException e) {
                data.addProperty("optimized", false);
                data.addProperty("error", e.getMessage());
                return CommandResult.success(data);
            }
            for (var operation : plan) {
                JsonObject step = new JsonObject();
                step.addProperty("item", operation.item());
                step.addProperty("quantity", operation.quantity());
                step.addProperty("cost", operation.cost());
                totalCost += operation.cost();
                steps.add(step);
            }
        } else if (cost.output() > 0) {
            JsonObject step = new JsonObject();
            step.addProperty("item", target);
            step.addProperty("quantity", cost.output());
            totalCost = cost.ingredients();
            step.addProperty("cost", totalCost);
            steps.add(step);
        }
        data.addProperty("optimized", true);
        data.addProperty("target_item", target);
        data.addProperty("target_quantity", quantity);
        data.addProperty("total_cost", totalCost);
        data.addProperty("steps", steps.size());
        data.add("crafting_steps", steps);
        return CommandResult.success(data);
    }

    record CraftingCost(int output, int ingredients) {}

    /** Estimate the cheapest complete direct plan using a single variant. */
    static CraftingCost directCost(CraftingRecipes.Recipe recipe, int needed, Map<String, Integer> inventory) {
        CraftingCost best = null;
        for (var variant : recipe.variants()) {
            Map<String, Integer> remaining = new HashMap<>(inventory);
            int batches = variant.craftsFor(needed);
            int cost = 0;
            int completed = 0;
            for (; completed < batches; completed++) {
                String[] assigned = variant.allocate(remaining);
                if (assigned == null) {
                    break;
                }
                for (String ingredient : assigned) {
                    if (ingredient != null) {
                        remaining.merge(ingredient, -1, Integer::sum);
                        cost++;
                    }
                }
            }
            if (completed == batches && (best == null || cost < best.ingredients())) {
                best = new CraftingCost(completed * variant.output(), cost);
            }
        }
        return best;
    }

    private static int quantity(JsonObject params) {
        return params.has("quantity") ? params.get("quantity").getAsInt() : 1;
    }
}
