package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicReference;
import net.minecraft.client.Minecraft;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;

class PlaceRecipeCommandHandlerTest {
    @Test
    void rejectsOversizedBatchBeforeSchedulingAnyClicks() throws Exception {
        Minecraft client = mock(Minecraft.class);
        JsonObject placement = new JsonObject();
        placement.addProperty("selector", "minecraft:wheat");
        placement.addProperty("grid_slot", 1);
        JsonArray placements = new JsonArray();
        placements.add(placement);
        JsonObject params = new JsonObject();
        params.add("placements", placements);
        params.addProperty("expected_output", "minecraft:bread");
        params.addProperty(
                "crafts",
                PlaceRecipeCommandHandler.MAX_CRAFTS_PER_REQUEST + 1);

        CommandResult result = new PlaceRecipeCommandHandler()
                .execute(params, client, mock(IBaritone.class), null)
                .get();

        assertFalse(result.isSuccess());
        assertEquals(
                "'crafts' must be between 1 and 3; split larger recipe jobs into bounded requests",
                result.getErrorMessage());
    }

    @Test
    void cancelledFutureDoesNotBeginQueuedCraft() {
        Minecraft client = mock(Minecraft.class);
        AtomicReference<Runnable> scheduled = new AtomicReference<>();
        doAnswer(invocation -> {
            scheduled.set(invocation.getArgument(0));
            return null;
        }).when(client).execute(any(Runnable.class));

        JsonObject placement = new JsonObject();
        placement.addProperty("selector", "minecraft:wheat");
        placement.addProperty("grid_slot", 1);
        JsonArray placements = new JsonArray();
        placements.add(placement);
        JsonObject params = new JsonObject();
        params.add("placements", placements);
        params.addProperty("expected_output", "minecraft:bread");

        CompletableFuture<CommandResult> result =
            new PlaceRecipeCommandHandler().execute(
                params, client, mock(IBaritone.class), null);

        assertFalse(result.isDone());
        assertTrue(result.cancel(true));
        scheduled.get().run();
        assertTrue(result.isCancelled());
    }

    @Test
    void oversizedKnownRecipeRefusesBeforeSchedulingAnyClicks() {
        // Six slabs per craft. Nineteen cannot fit the three-craft budget.
        var result = PlaceRecipeCommandHandler.craftKnownRecipe(null, "birch_slab", 19, "item").join();
        assertFalse(result.getData().get("crafted").getAsBoolean());
        assertTrue(result.getData().get("retry_safe").getAsBoolean());
        assertEquals(0, result.getData().get("crafts_completed").getAsInt());
    }

    @Test
    void unknownAdvancedCraftNeverInvitesReplay() {
        var data = AdvancedCraftCommandHandler.summarize(null, 1).getData();
        assertFalse(data.get("success").getAsBoolean());
        assertFalse(data.get("retry_safe").getAsBoolean());
        assertEquals(0, data.get("steps_completed").getAsInt());
    }

    @Test
    void skipsCustomizedBowEvenWhenRecipeRequestsBowByExactId() {
        net.minecraft.SharedConstants.tryDetectVersion();
        net.minecraft.server.Bootstrap.bootStrap();
        // Bootstrap alone does not bind the client registry's data components.
        var type = net.minecraft.core.Holder.direct(net.minecraft.world.item.Items.BOW,
                net.minecraft.core.component.DataComponentMap.builder()
                        .set(net.minecraft.core.component.DataComponents.MAX_STACK_SIZE, 1)
                        .set(net.minecraft.core.component.DataComponents.MAX_DAMAGE, 384)
                        .set(net.minecraft.core.component.DataComponents.DAMAGE, 0).build());
        var bow = new net.minecraft.world.item.ItemStack(type);
        assertTrue(PlaceRecipeCommandHandler.plainIngredient(bow));
        bow.set(net.minecraft.core.component.DataComponents.CUSTOM_NAME,
                net.minecraft.network.chat.Component.literal("Keep"));
        assertFalse(PlaceRecipeCommandHandler.plainIngredient(bow));
        var damaged = new net.minecraft.world.item.ItemStack(type);
        damaged.setDamageValue(1);
        assertFalse(PlaceRecipeCommandHandler.plainIngredient(damaged));
    }

    @Test
    void incompleteStackCannotQualifyAsPlain() {
        var stack = org.mockito.Mockito.mock(net.minecraft.world.item.ItemStack.class);
        org.mockito.Mockito.when(stack.getCount()).thenReturn(1);
        org.mockito.Mockito.when(stack.getMaxStackSize()).thenReturn(64);
        assertFalse(PlaceRecipeCommandHandler.plainIngredient(stack));
    }
}
