package com.minecraftbot.baritone;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import net.minecraft.core.registries.Registries;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.AbstractFurnaceMenu;
import net.minecraft.world.inventory.AnvilMenu;
import net.minecraft.world.inventory.BrewingStandMenu;
import net.minecraft.world.inventory.StonecutterMenu;
import net.minecraft.world.inventory.LoomMenu;
import net.minecraft.world.inventory.CrafterMenu;
import net.minecraft.world.inventory.LecternMenu;
import net.minecraft.world.inventory.BeaconMenu;
import net.minecraft.world.inventory.SmithingMenu;
import net.minecraft.world.inventory.CartographyTableMenu;
import net.minecraft.world.inventory.GrindstoneMenu;
import net.minecraft.world.inventory.ChestMenu;
import net.minecraft.world.inventory.HopperMenu;
import net.minecraft.world.inventory.DispenserMenu;
import net.minecraft.world.inventory.ShulkerBoxMenu;
import net.minecraft.world.inventory.EnchantmentMenu;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.alchemy.PotionBrewing;

/** Snapshot on the game thread. Only the server decides the actual result. */
final class WorkstationEvidence {
    private WorkstationEvidence() {}

    static void add(JsonObject data, AbstractContainerMenu menu, Player player) {
        if (menu instanceof BrewingStandMenu stand) {
            data.add("brewing", brewing(stand, player.level().potionBrewing()));
        } else if (menu instanceof EnchantmentMenu table) {
            data.add("enchanting", enchanting(table, player));
        } else if (menu instanceof AnvilMenu anvil) {
            data.addProperty("anvil_level_cost", anvil.getCost());
            data.addProperty("player_level", player.experienceLevel);
        } else if (menu instanceof StonecutterMenu stonecutter) {
            data.addProperty("selected_recipe_index", stonecutter.getSelectedRecipeIndex());
            data.addProperty("visible_recipe_count", stonecutter.getNumberOfVisibleRecipes());
            var choices = new JsonArray();
            var context = net.minecraft.world.item.crafting.display.SlotDisplayContext.fromLevel(player.level());
            for (var entry : stonecutter.getVisibleRecipes().entries()) {
                var stack = entry.recipe().optionDisplay().resolveForFirstStack(context);
                choices.add(ItemStackJsonSerializer.serialize(stack, choices.size()));
            }
            data.add("visible_recipes", choices);
        } else if (menu instanceof LoomMenu loom) {
            data.addProperty("selected_pattern_index", loom.getSelectedBannerPatternIndex());
            JsonArray patterns = new JsonArray();
            loom.getSelectablePatterns().forEach(pattern -> patterns.add(pattern.getRegisteredName()));
            data.add("selectable_patterns", patterns);
        } else if (menu instanceof CrafterMenu crafter) {
            JsonArray disabled = new JsonArray();
            for (int i = 0; i < 9; i++) disabled.add(crafter.isSlotDisabled(i));
            data.add("disabled_slots", disabled);
            data.addProperty("powered", crafter.isPowered());
        } else if (menu instanceof LecternMenu lectern) {
            data.addProperty("page", lectern.getPage());
            data.addProperty("book_present", !lectern.getBook().isEmpty());
            var book = lectern.getBook();
            var written = book.get(net.minecraft.core.component.DataComponents.WRITTEN_BOOK_CONTENT);
            var writable = book.get(net.minecraft.core.component.DataComponents.WRITABLE_BOOK_CONTENT);
            data.addProperty("page_count", written != null ? written.pages().size() : writable != null ? writable.pages().size() : 0);
        } else if (menu instanceof BeaconMenu beacon) {
            data.addProperty("levels", beacon.getLevels());
            data.addProperty("has_payment", beacon.hasPayment());
            data.addProperty("primary_effect", beacon.getPrimaryEffect() == null ? "" : beacon.getPrimaryEffect().getRegisteredName());
            data.addProperty("secondary_effect", beacon.getSecondaryEffect() == null ? "" : beacon.getSecondaryEffect().getRegisteredName());
        } else if (menu instanceof SmithingMenu smithing) {
            data.addProperty("has_recipe_error", smithing.hasRecipeError());
        } else if (menu instanceof CartographyTableMenu) {
            data.addProperty("workstation", "cartography");
        } else if (menu instanceof GrindstoneMenu) {
            data.addProperty("workstation", "grindstone");
        } else if (menu instanceof AbstractFurnaceMenu furnace) {
            data.addProperty("cooking_progress", furnace.getBurnProgress());
            data.addProperty("fuel_progress", furnace.getLitProgress());
            data.addProperty("lit", furnace.isLit());
        } else if (menu instanceof ChestMenu || menu instanceof HopperMenu || menu instanceof DispenserMenu || menu instanceof ShulkerBoxMenu) {
            data.addProperty("workstation", "storage");
        } else {
            return;
        }
        data.addProperty("workstation_token", token(menu));
    }

    // Exclude advancing timers. Bind even identical-looking stacks with different components.
    static String token(AbstractContainerMenu menu) {
        StringBuilder key = new StringBuilder(menu.getClass().getName())
            .append(':').append(menu.containerId).append(':').append(menu.getStateId());
        for (var slot : menu.slots) append(key, slot.getItem());
        append(key, menu.getCarried());
        if (menu instanceof EnchantmentMenu table) {
            key.append(':').append(table.getEnchantmentSeed());
            for (int i = 0; i < 3; i++) {
                key.append(':').append(table.costs[i]).append(':').append(table.enchantClue[i])
                    .append(':').append(table.levelClue[i]);
            }
        }
        if (menu instanceof StonecutterMenu stonecutter) {
            key.append(":recipe:").append(stonecutter.getSelectedRecipeIndex());
            for (var entry : stonecutter.getVisibleRecipes().entries())
                key.append('/').append(entry.recipe().optionDisplay().hashCode());
        }
        if (menu instanceof LoomMenu loom) key.append(":pattern:").append(loom.getSelectedBannerPatternIndex()).append('/').append(loom.getSelectablePatterns());
        if (menu instanceof CrafterMenu crafter) {
            key.append(":powered:").append(crafter.isPowered());
            for (int i = 0; i < 9; i++) key.append(":disabled:").append(crafter.isSlotDisabled(i));
        }
        if (menu instanceof LecternMenu lectern) key.append(":page:").append(lectern.getPage());
        if (menu instanceof AnvilMenu anvil) key.append(":cost:").append(anvil.getCost());
        if (menu instanceof BeaconMenu beacon) key.append(":effects:").append(beacon.getPrimaryEffect()).append('/').append(beacon.getSecondaryEffect()).append('/').append(beacon.getLevels());
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                .digest(key.toString().getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException impossible) {
            throw new AssertionError(impossible);
        }
    }

    private static void append(StringBuilder key, ItemStack stack) {
        key.append(':').append(stack.getCount()).append('/').append(ItemStack.hashItemAndComponents(stack));
    }

    static boolean matches(AbstractContainerMenu menu, JsonObject params) {
        var value = params.get("workstation_token");
        return (menu instanceof BrewingStandMenu || menu instanceof EnchantmentMenu
                || menu instanceof AnvilMenu || menu instanceof AbstractFurnaceMenu
                || menu instanceof StonecutterMenu || menu instanceof LoomMenu || menu instanceof CrafterMenu
                || menu instanceof LecternMenu || menu instanceof BeaconMenu || menu instanceof SmithingMenu
                || menu instanceof CartographyTableMenu || menu instanceof GrindstoneMenu
                || menu instanceof ChestMenu || menu instanceof HopperMenu || menu instanceof DispenserMenu || menu instanceof ShulkerBoxMenu)
            && value != null && value.isJsonPrimitive() && value.getAsJsonPrimitive().isString()
            && token(menu).equals(value.getAsString());
    }

    static JsonObject brewing(BrewingStandMenu stand, PotionBrewing recipes) {
        JsonObject data = new JsonObject();
        data.addProperty("fuel", stand.getFuel());
        data.addProperty("ticks_remaining", stand.getBrewingTicks());
        data.addProperty("ingredient_slot", 3);
        data.addProperty("fuel_slot", 4);
        ItemStack ingredient = stand.getSlot(3).getItem();
        JsonArray bottles = new JsonArray();
        for (int slot = 0; slot < 3; slot++) {
            ItemStack input = stand.getSlot(slot).getItem();
            JsonObject bottle = new JsonObject();
            bottle.addProperty("slot", slot);
            boolean mixes = !input.isEmpty() && !ingredient.isEmpty() && recipes.hasMix(input, ingredient);
            bottle.addProperty("can_mix", mixes);
            if (mixes) bottle.add("preview", ContainerEvidence.item(recipes.mix(ingredient, input.copy())));
            bottles.add(bottle);
        }
        data.add("bottles", bottles);
        JsonArray candidates = new JsonArray();
        for (int i = 5; i < stand.slots.size(); i++) {
            ItemStack candidate = stand.getSlot(i).getItem();
            if (candidate.isEmpty() || !recipes.isIngredient(candidate)) continue;
            for (int bottle = 0; bottle < 3; bottle++) {
                ItemStack input = stand.getSlot(bottle).getItem();
                if (!input.isEmpty() && recipes.hasMix(input, candidate)) {
                    candidates.add(i);
                    break;
                }
            }
        }
        data.add("ingredient_candidates", candidates);
        return data;
    }

    static JsonObject enchanting(EnchantmentMenu table, Player player) {
        JsonObject data = new JsonObject();
        data.addProperty("item_slot", 0);
        data.addProperty("lapis_slot", 1);
        data.addProperty("lapis", table.getGoldCount());
        data.addProperty("player_level", player.experienceLevel);
        JsonArray offers = new JsonArray();
        var registry = player.registryAccess().lookupOrThrow(Registries.ENCHANTMENT);
        for (int index = 0; index < 3; index++) {
            JsonObject offer = new JsonObject();
            offer.addProperty("index", index);
            offer.addProperty("required_level", table.costs[index]);
            offer.addProperty("level_cost", index + 1);
            offer.addProperty("lapis_cost", index + 1);
            offer.addProperty("clue_level", table.levelClue[index]);
            if (table.enchantClue[index] >= 0) {
                registry.get(table.enchantClue[index]).ifPresent(holder ->
                    offer.addProperty("clue", holder.getRegisteredName()));
            }
            offer.addProperty("available", offer.has("clue") && eligible(table, player, index));
            offers.add(offer);
        }
        data.add("offers", offers);
        return data;
    }

    static boolean eligible(EnchantmentMenu table, Player player, int index) {
        return index >= 0 && index < 3 && table.costs[index] > 0 && table.levelClue[index] > 0
            && table.enchantClue[index] >= 0 && !player.isSpectator() && !player.hasInfiniteMaterials()
            && table.getCarried().isEmpty() && table.getSlot(0).getItem().getCount() == 1
            && table.getSlot(0).getItem().isEnchantable() && table.getSlot(1).getItem().getItem() == Items.LAPIS_LAZULI
            && table.getGoldCount() >= index + 1 && player.experienceLevel >= Math.max(index + 1, table.costs[index]);
    }
}
