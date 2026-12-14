package com.minecraftbot.baritone;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import com.google.gson.JsonObject;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.entity.player.Player;
import net.minecraft.core.component.DataComponents;
import net.minecraft.world.item.enchantment.Enchantable;
import net.minecraft.world.item.enchantment.ItemEnchantments;
import net.minecraft.world.inventory.BrewingStandMenu;
import net.minecraft.world.inventory.EnchantmentMenu;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.alchemy.PotionBrewing;
import net.minecraft.world.item.alchemy.PotionContents;
import net.minecraft.world.item.alchemy.Potions;
import net.minecraft.world.item.crafting.display.*;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

class WorkstationEvidenceTest {
    @Test
    void craftingDisplayPreservesOutputCountAndAlternatives() {
        var context = mock(net.minecraft.util.context.ContextMap.class);
        var entry = mock(RecipeDisplayEntry.class);
        var display = mock(ShapelessCraftingRecipeDisplay.class);
        var input = mock(SlotDisplay.class);
        var output = ItemStackJsonSerializerTest.stack(Items.OAK_PLANKS, 0).copyWithCount(4);
        var log = ItemStackJsonSerializerTest.stack(Items.OAK_LOG, 0);
        when(entry.display()).thenReturn(display);
        when(entry.id()).thenReturn(new RecipeDisplayId(7));
        when(display.ingredients()).thenReturn(java.util.List.of(input));
        when(entry.resultItems(context)).thenReturn(java.util.List.of(output));
        when(input.resolveForStacks(context)).thenReturn(java.util.List.of(log));
        var row = RecipeCommandHandler.describe(entry, context, "minecraft:oak_planks");
        assertEquals("minecraft:oak_planks", row.get("id").getAsString());
        assertEquals(4, row.get("yield").getAsInt());
        assertEquals(7, row.get("display_id").getAsInt());
        assertEquals("minecraft:oak_log", row.getAsJsonArray("ingredients").get(0).getAsJsonArray().get(0).getAsString());
        assertNull(RecipeCommandHandler.describe(entry, context, "minecraft:stick"));
    }

    @BeforeAll
    static void bootstrap() {
        net.minecraft.SharedConstants.tryDetectVersion();
        net.minecraft.server.Bootstrap.bootStrap();
    }

    @Test
    void previewsDistinguishWaterAwkwardAndInvalidInputsWithoutMutatingSlots() {
        var recipes = mock(PotionBrewing.class);
        var player = mock(Player.class);
        var level = mock(net.minecraft.world.level.Level.class);
        when(player.level()).thenReturn(level);
        when(level.potionBrewing()).thenReturn(recipes);
        var inv = new SimpleContainer(5);
        var values = new net.minecraft.world.inventory.SimpleContainerData(2);
        var inventory = new net.minecraft.world.entity.player.Inventory(player, new net.minecraft.world.entity.EntityEquipment());
        var stand = new BrewingStandMenu(3, inventory, inv, values);
        inv.setItem(0, bottle(Items.POTION, Potions.WATER));
        inv.setItem(3, stack(Items.NETHER_WART));
        when(recipes.hasMix(inv.getItem(0), inv.getItem(3))).thenReturn(true);
        var awkward = bottle(Items.POTION, Potions.AWKWARD);
        when(recipes.mix(eq(inv.getItem(3)), any())).thenReturn(awkward);
        values.set(0, 85);
        values.set(1, 7);
        var ingredient = inv.getItem(3);
        inventory.setItem(9, ingredient);
        when(recipes.isIngredient(ingredient)).thenReturn(true);
        var data = WorkstationEvidence.brewing(stand, recipes);
        assertEquals(5, data.getAsJsonArray("ingredient_candidates").get(0).getAsInt());
        assertEquals(7, data.get("fuel").getAsInt());
        assertEquals(85, data.get("ticks_remaining").getAsInt());
        var bottles = data.getAsJsonArray("bottles");
        assertEquals(3, bottles.size());
        var preview = bottles.get(0).getAsJsonObject().getAsJsonObject("preview");
        assertEquals("minecraft:awkward", potion(preview).get("id").getAsString());
        assertEquals("minecraft:water", potion(ContainerEvidence.item(inv.getItem(0))).get("id").getAsString());
        assertFalse(bottles.get(1).getAsJsonObject().get("can_mix").getAsBoolean());
        inv.setItem(3, stack(Items.DIRT));
        assertFalse(WorkstationEvidence.brewing(stand, recipes).getAsJsonArray("bottles")
            .get(0).getAsJsonObject().has("preview"));
        var healing = bottle(Items.SPLASH_POTION, Potions.HEALING);
        var effect = potion(ContainerEvidence.item(healing)).getAsJsonArray("effects").get(0).getAsJsonObject();
        assertEquals("minecraft:instant_health", effect.get("id").getAsString());
    }

    private static ItemStack stack(net.minecraft.world.item.Item item) {
        ItemStack result = ItemStackJsonSerializerTest.stack(item, 0);
        if (item == Items.LAPIS_LAZULI) result.set(DataComponents.MAX_STACK_SIZE, 64);
        if (item == Items.BOOK) {
            result.set(DataComponents.ENCHANTABLE, new Enchantable(1));
            result.set(DataComponents.ENCHANTMENTS, ItemEnchantments.EMPTY);
        }
        return result;
    }

    private static ItemStack bottle(net.minecraft.world.item.Item item,
                                    net.minecraft.core.Holder<net.minecraft.world.item.alchemy.Potion> base) {
        ItemStack result = stack(item);
        result.set(DataComponents.POTION_CONTENTS, new PotionContents(base));
        return result;
    }

    private static JsonObject potion(JsonObject item) {
        return item.getAsJsonObject("components").getAsJsonObject("minecraft:potion_contents");
    }

    @Test
    void resourceGateAndChangedOfferInvalidateSelection() {
        Player player = mock(Player.class);
        var menu = new EnchantmentMenu(5, new net.minecraft.world.entity.player.Inventory(player, new net.minecraft.world.entity.EntityEquipment()));
        menu.getSlot(0).set(stack(Items.BOOK));
        menu.getSlot(1).set(stack(Items.LAPIS_LAZULI).copyWithCount(3));
        menu.costs[2] = 30;
        menu.enchantClue[2] = 1;
        menu.levelClue[2] = 2;
        player.experienceLevel = 29;
        assertFalse(WorkstationEvidence.eligible(menu, player, 2));
        player.experienceLevel = 30;
        assertTrue(WorkstationEvidence.eligible(menu, player, 2));
        JsonObject params = new JsonObject();
        params.addProperty("workstation_token", WorkstationEvidence.token(menu));
        assertTrue(WorkstationEvidence.matches(menu, params));
        menu.levelClue[2]++;
        assertFalse(WorkstationEvidence.matches(menu, params));
        menu.levelClue[2]--;
        menu.getSlot(1).getItem().shrink(1);
        assertFalse(WorkstationEvidence.matches(menu, params));
        assertFalse(WorkstationEvidence.eligible(menu, player, 2));
        assertFalse(WorkstationEvidence.eligible(menu, player, 3));
    }

    @Test
    void onlyTheMatchingStoredClueCountsForBooks() {
        var book = stack(Items.BOOK);
        var output = ContainerEvidence.item(stack(Items.ENCHANTED_BOOK));
        var offer = new JsonObject();
        offer.addProperty("clue", "minecraft:efficiency");
        offer.addProperty("clue_level", 2);
        assertFalse(SelectEnchantmentCommandHandler.resultMatches(book, output, offer));
        var clue = new JsonObject();
        clue.addProperty("id", "minecraft:efficiency");
        clue.addProperty("level", 2);
        output.getAsJsonArray("stored_enchantments").add(clue);
        assertTrue(SelectEnchantmentCommandHandler.resultMatches(book, output, offer));
        clue.addProperty("level", 1);
        assertFalse(SelectEnchantmentCommandHandler.resultMatches(book, output, offer));
        assertTrue(MutationLedger.ROUTES.contains("select_enchantment"));
        var params = new JsonObject();
        params.addProperty("index", "1");
        assertEquals(-1, SelectEnchantmentCommandHandler.integer(params, "index"));
        params.addProperty("index", 1.5);
        assertEquals(-1, SelectEnchantmentCommandHandler.integer(params, "index"));
    }
}
