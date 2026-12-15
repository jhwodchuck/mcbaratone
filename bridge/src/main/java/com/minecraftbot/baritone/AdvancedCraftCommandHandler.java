package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.inventory.CraftingMenu;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;

/** Execute one bounded direct craft, opening a reachable workbench when requested. */
public class AdvancedCraftCommandHandler extends AsyncCommandHandler {
    private static final int WORKBENCH_SEARCH_RADIUS = 5;
    private static final int WORKBENCH_OPEN_POLLS = 30;
    private static final long WORKBENCH_OPEN_POLL_MS = 50L;

    @Override public boolean requiresPlayer() { return true; }
    @Override public String getCommandName() { return "craft_advanced"; }

    @Override
    public CompletableFuture<CommandResult> execute(JsonObject params, Minecraft client,
                                                     IBaritone baritone, Socket socket) {
        String item = params.has("item") ? params.get("item").getAsString() : "";
        int quantity = params.has("quantity") ? params.get("quantity").getAsInt() : 1;
        boolean useWorkbench = params.has("use_workbench") && params.get("use_workbench").getAsBoolean();
        var recipe = CraftingRecipes.get(item);
        String error = validate(item, quantity, recipe);
        if (error != null) {
            return CompletableFuture.completedFuture(CommandResult.error(error));
        }

        var result = new CompletableFuture<CommandResult>();
        var active = new AtomicReference<CompletableFuture<CommandResult>>();
        result.whenComplete((value, failure) -> {
            if (result.isCancelled()) {
                var child = active.get();
                if (child != null) child.cancel(false);
            }
        });
        // Poll for the server-opened screen off the client thread.
        CompletableFuture.runAsync(() -> {
            try {
                if (result.isDone()) return;
                int minimumYield = Math.ceilDiv(quantity, PlaceRecipeCommandHandler.MAX_CRAFTS_PER_REQUEST);
                boolean needsTable = recipe.variants().stream().noneMatch(variant ->
                        variant.output() >= minimumYield && !variant.requiresTable());
                boolean tableVariant = recipe.variants().stream().anyMatch(variant ->
                        variant.output() >= minimumYield && variant.requiresTable());
                if (!needsTable && tableVariant && useWorkbench) {
                    needsTable = client.submit(() -> client.player != null && !isWorkbenchOpen(client)
                            && recipe.select(PlaceRecipeCommandHandler.craftingInventory(client), false,
                                    minimumYield) == null).get(2, TimeUnit.SECONDS);
                }
                if (needsTable && !ensureWorkbenchAccess(client, useWorkbench, result)) {
                    result.complete(CommandResult.error("Cannot access workbench for " + recipe.item()));
                    return;
                }
                if (result.isDone()) return;
                var child = PlaceRecipeCommandHandler.craftKnownRecipe(client, recipe.item(), quantity,
                        "item");
                active.set(child);
                if (result.isCancelled()) child.cancel(false);
                child.whenComplete((outcome, failure) -> {
                    result.complete(failure == null ? summarize(outcome, quantity) : unknownCraft());
                });
            } catch (InterruptedException failure) {
                Thread.currentThread().interrupt();
                result.complete(CommandResult.error("Interrupted while preparing craft"));
            } catch (Exception failure) {
                result.complete(CommandResult.error("Could not prepare direct craft: " + failure));
            }
        });
        return result;
    }

    static String validate(String item, int quantity, CraftingRecipes.Recipe recipe) {
        if (item.isBlank() || quantity <= 0) return "Item and positive quantity required";
        if (recipe == null) return "Unknown recipe: " + CraftingRecipes.normalize(item);
        if (recipe.variants().stream().noneMatch(variant ->
                variant.craftsFor(quantity) <= PlaceRecipeCommandHandler.MAX_CRAFTS_PER_REQUEST)) {
            return "Crafting quantity exceeds the direct batch limit; split the recipe in Python";
        }
        return null;
    }

    static CommandResult summarize(CommandResult outcome, int quantity) {
        if (outcome == null || outcome.getData() == null) return unknownCraft();
        var payload = outcome.getData();
        var data = payload == null ? new JsonObject() : payload.deepCopy();
        boolean complete = outcome.isSuccess() && data.has("crafted") && data.get("crafted").getAsBoolean()
                && data.has("count") && data.get("count").getAsInt() >= quantity;
        data.addProperty("success", complete);
        data.addProperty("steps_completed", complete ? 1 : 0);
        data.addProperty("total_steps", 1);
        if (complete) return CommandResult.success(data);
        String error = outcome.getErrorMessage();
        if (error == null && data.has("error")) error = data.get("error").getAsString();
        return new CommandResult(false, data, error == null ? "Incomplete verified craft" : error);
    }

    static CommandResult unknownCraft() {
        var data = new JsonObject();
        data.addProperty("success", false);
        data.addProperty("steps_completed", 0);
        data.addProperty("total_steps", 1);
        data.addProperty("retry_safe", false);
        data.addProperty("error", "Craft outcome unknown");
        return CommandResult.success(data);
    }

    private boolean isWorkbenchOpen(Minecraft client) {
        return client.player != null && client.player.containerMenu instanceof CraftingMenu;
    }

    private boolean ensureWorkbenchAccess(Minecraft client, boolean useWorkbench,
                                          CompletableFuture<CommandResult> result) {
        try {
            boolean accepted = client.submit(() -> {
                if (result.isDone()) return false;
                if (isWorkbenchOpen(client)) return true;
                if (!useWorkbench || client.player == null || client.level == null || client.gameMode == null) {
                    return false;
                }
                BlockPos workbench = findReachableWorkbench(client);
                return workbench != null && interactWithWorkbench(client, workbench);
            }).get(2, TimeUnit.SECONDS);
            if (!accepted) return false;

            for (int poll = 0; poll < WORKBENCH_OPEN_POLLS && !result.isDone(); poll++) {
                if (client.submit(() -> isWorkbenchOpen(client)).get(2, TimeUnit.SECONDS)) return true;
                Thread.sleep(WORKBENCH_OPEN_POLL_MS);
            }
            return false;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return false;
        } catch (Exception e) {
            logger.warn("Failed to open crafting table", e);
            return false;
        }
    }

    private BlockPos findReachableWorkbench(Minecraft client) {
        BlockPos origin = client.player.blockPosition();
        Vec3 eyePosition = client.player.getEyePosition();
        BlockPos nearest = null;
        double nearestDistance = Double.MAX_VALUE;

        for (BlockPos candidate : BlockPos.withinManhattan(
                origin, WORKBENCH_SEARCH_RADIUS, WORKBENCH_SEARCH_RADIUS,
                WORKBENCH_SEARCH_RADIUS)) {
            if (!client.level.getBlockState(candidate).is(Blocks.CRAFTING_TABLE)) {
                continue;
            }
            double distance = eyePosition.distanceToSqr(Vec3.atCenterOf(candidate));
            if (distance <= WORKBENCH_SEARCH_RADIUS * WORKBENCH_SEARCH_RADIUS
                    && distance < nearestDistance) {
                nearest = candidate.immutable();
                nearestDistance = distance;
            }
        }
        return nearest;
    }

    private boolean interactWithWorkbench(Minecraft client, BlockPos workbench) {
        BlockHitResult hitResult = new BlockHitResult(
            Vec3.atCenterOf(workbench), Direction.UP, workbench, false);
        boolean accepted = client.gameMode.useItemOn(
            client.player, InteractionHand.MAIN_HAND, hitResult).consumesAction();
        if (accepted) {
            client.player.swing(InteractionHand.MAIN_HAND);
        }
        return accepted;
    }

}
