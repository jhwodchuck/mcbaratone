package com.minecraftbot.baritone;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import it.unimi.dsi.fastutil.objects.Object2IntMap;
import net.minecraft.core.Holder;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.enchantment.Enchantment;
import net.minecraft.world.item.enchantment.ItemEnchantments;
import net.minecraft.world.item.trading.MerchantOffer;

/** Shared, read-only JSON serialization for bridge item and merchant evidence. */
final class ItemStackJsonSerializer {
    private ItemStackJsonSerializer() {
    }

    static JsonObject serialize(ItemStack stack, int slot) {
        JsonObject itemData = new JsonObject();
        itemData.addProperty("slot", slot);
        itemData.addProperty("plain_for_repair", plainForRepair(stack));
        itemData.addProperty("plain_for_feed", !stack.isEmpty() && stack.isStackable()
                && stack.getCount() <= stack.getMaxStackSize()
                && ItemStack.isSameItemSameComponents(stack, new ItemStack(stack.typeHolder())));

        if (stack.isEmpty()) {
            itemData.addProperty("id", "minecraft:air");
            itemData.addProperty("count", 0);
            itemData.add("enchantments", new JsonArray());
            itemData.add("stored_enchantments", new JsonArray());
            itemData.add("components", new JsonObject());
            return itemData;
        }

        itemData.addProperty("id", BuiltInRegistries.ITEM.getKey(stack.getItem()).toString());
        itemData.addProperty("count", stack.getCount());
        itemData.addProperty("max_count", stack.getMaxStackSize());
        itemData.addProperty("component_hash", java.util.Objects.hashCode(stack.getComponents()));
        itemData.addProperty("damage", stack.getDamageValue());
        itemData.addProperty("max_damage", stack.getMaxDamage());
        itemData.addProperty("name", stack.getItem().toString());
        itemData.addProperty("display_name", stack.getHoverName().getString());

        JsonArray enchantments = serializeEnchantments(stack.get(DataComponents.ENCHANTMENTS));
        JsonArray storedEnchantments = serializeEnchantments(stack.get(DataComponents.STORED_ENCHANTMENTS));
        itemData.add("enchantments", enchantments);
        itemData.add("stored_enchantments", storedEnchantments);

        JsonObject components = new JsonObject();
        if (!enchantments.isEmpty()) {
            components.add("minecraft:enchantments", enchantments.deepCopy());
        }
        if (!storedEnchantments.isEmpty()) {
            components.add("minecraft:stored_enchantments", storedEnchantments.deepCopy());
        }
        var potion = stack.get(DataComponents.POTION_CONTENTS);
        if (potion != null) {
            JsonObject contents = new JsonObject();
            potion.potion().ifPresent(base -> contents.addProperty("id", base.getRegisteredName()));
            JsonArray effects = new JsonArray();
            for (var effect : potion.getAllEffects()) {
                JsonObject entry = new JsonObject();
                entry.addProperty("id", effect.getEffect().getRegisteredName());
                entry.addProperty("amplifier", effect.getAmplifier());
                entry.addProperty("duration_ticks", effect.getDuration());
                effects.add(entry);
            }
            contents.add("effects", effects);
            contents.addProperty("custom_effects", !potion.customEffects().isEmpty());
            components.add("minecraft:potion_contents", contents);
        }
        var mapId = stack.get(DataComponents.MAP_ID);
        if (mapId != null) components.addProperty("minecraft:map_id", mapId.id());
        var processing = stack.get(DataComponents.MAP_POST_PROCESSING);
        if (processing != null)
            components.addProperty("minecraft:map_post_processing", processing.name().toLowerCase(java.util.Locale.ROOT));
        var trim = stack.get(DataComponents.TRIM);
        if (trim != null) {
            JsonObject detail = new JsonObject();
            detail.addProperty("material", trim.material().getRegisteredName());
            detail.addProperty("pattern", trim.pattern().getRegisteredName());
            components.add("minecraft:trim", detail);
        }
        var name = stack.get(DataComponents.CUSTOM_NAME);
        if (name != null) itemData.addProperty("custom_name", name.getString());
        var layers = stack.get(DataComponents.BANNER_PATTERNS);
        if (layers != null && !layers.layers().isEmpty()) {
            JsonArray patterns = new JsonArray();
            for (var layer : layers.layers()) {
                JsonObject pattern = new JsonObject();
                pattern.addProperty("pattern", layer.pattern().getRegisteredName());
                pattern.addProperty("color", layer.color().getName());
                patterns.add(pattern);
            }
            components.add("minecraft:banner_patterns", patterns);
        }
        var tracker = stack.get(DataComponents.LODESTONE_TRACKER);
        if (tracker != null) tracker.target().ifPresent(target -> {
            JsonObject place = new JsonObject();
            place.addProperty("dimension", target.dimension().identifier().toString());
            place.addProperty("x", target.pos().getX());
            place.addProperty("y", target.pos().getY());
            place.addProperty("z", target.pos().getZ());
            components.add("minecraft:lodestone_tracker", place);
        });
        itemData.add("components", components);
        return itemData;
    }

    /** Compare every component without modifying the observed stack or exporting private item data. */
    private static boolean plainForRepair(ItemStack stack) {
        if (stack.isEmpty() || stack.getCount() != 1 || !stack.isDamageableItem()) {
            return false;
        }
        ItemStack plain = new ItemStack(stack.typeHolder());
        plain.setDamageValue(stack.getDamageValue());
        return ItemStack.isSameItemSameComponents(stack, plain);
    }

    static JsonObject serializeMerchantOffer(MerchantOffer offer, int index) {
        JsonObject data = new JsonObject();
        data.addProperty("index", index);
        data.addProperty("payment_a_slot", 0);
        data.addProperty("payment_b_slot", 1);
        data.addProperty("result_slot", 2);
        data.add("base_cost_a", serialize(offer.getBaseCostA(), 0));
        data.add("cost_a", serialize(offer.getCostA(), 0));
        data.add("cost_b", serialize(offer.getCostB(), 1));
        data.add("result", serialize(offer.getResult(), 2));
        data.addProperty("uses", offer.getUses());
        data.addProperty("max_uses", offer.getMaxUses());
        data.addProperty("demand", offer.getDemand());
        data.addProperty("special_price", offer.getSpecialPriceDiff());
        data.addProperty("price_multiplier", offer.getPriceMultiplier());
        data.addProperty("xp", offer.getXp());
        data.addProperty("reward_exp", offer.shouldRewardExp());
        data.addProperty("out_of_stock", offer.isOutOfStock());
        data.addProperty("needs_restock", offer.needsRestock());
        data.addProperty("available", !offer.isOutOfStock());
        return data;
    }

    static JsonArray serializeEnchantments(ItemEnchantments enchantments) {
        JsonArray values = new JsonArray();
        if (enchantments == null) {
            return values;
        }
        for (Object2IntMap.Entry<Holder<Enchantment>> entry : enchantments.entrySet()) {
            JsonObject value = new JsonObject();
            String id = entry.getKey().unwrapKey()
                .map(key -> key.identifier().toString())
                .orElseGet(entry.getKey()::getRegisteredName);
            value.addProperty("id", id);
            value.addProperty("level", entry.getIntValue());
            values.add(value);
        }
        return values;
    }
}
