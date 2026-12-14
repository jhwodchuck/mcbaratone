package com.minecraftbot.baritone;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.level.LevelReader;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.entity.CampfireBlockEntity;
import net.minecraft.world.level.block.entity.ConduitBlockEntity;
import net.minecraft.world.level.block.entity.SignBlockEntity;
import net.minecraft.world.level.block.state.BlockState;

/** Client-observable utility-block evidence; missing client data is left absent. */
final class UtilityBlockEvidence {
    private UtilityBlockEvidence() { }

    static void append(JsonObject result, LevelReader level, BlockPos pos, BlockState state, boolean filterText) {
        result.addProperty("neighbor_signal", level.getBestNeighborSignal(pos));
        if (state.isSignalSource()) {
            int signal = 0;
            JsonObject faces = new JsonObject();
            for (Direction direction : Direction.values()) {
                int value = state.getSignal(level, pos, direction);
                faces.addProperty(direction.getName(), value);
                signal = Math.max(signal, value);
            }
            result.addProperty("redstone_signal", signal);
            result.add("redstone_signal_by_face", faces);
        }
        BlockEntity entity = level.getBlockEntity(pos);
        if (entity == null) return;
        JsonObject data = new JsonObject();
        data.addProperty("type", BuiltInRegistries.BLOCK_ENTITY_TYPE.getKey(entity.getType()).toString());
        if (entity instanceof net.minecraft.world.level.block.entity.BellBlockEntity bell)
            data.addProperty("shaking", bell.shaking);
        if (entity instanceof SignBlockEntity sign) {
            data.add("front_text", lines(sign.getFrontText().getMessages(filterText)));
            data.add("back_text", lines(sign.getBackText().getMessages(filterText)));
            data.addProperty("waxed", sign.isWaxed());
        }
        if (entity instanceof CampfireBlockEntity campfire) {
            JsonArray cooking = new JsonArray();
            for (var stack : campfire.getItems()) {
                JsonObject item = new JsonObject();
                item.addProperty("item", BuiltInRegistries.ITEM.getKey(stack.getItem()).toString());
                item.addProperty("count", stack.getCount());
                cooking.add(item);
            }
            data.add("cooking", cooking);
        }
        if (entity instanceof ConduitBlockEntity conduit) data.addProperty("active", conduit.isActive());
        result.add("block_entity", data);
    }

    private static JsonArray lines(net.minecraft.network.chat.Component[] messages) {
        JsonArray lines = new JsonArray();
        for (var message : messages) lines.add(message.getString());
        return lines;
    }
}
