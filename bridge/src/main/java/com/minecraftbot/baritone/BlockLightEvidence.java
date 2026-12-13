package com.minecraftbot.baritone;

import com.google.gson.JsonObject;
import net.minecraft.core.BlockPos;
import net.minecraft.core.SectionPos;
import net.minecraft.world.level.LevelReader;
import net.minecraft.world.level.LightLayer;
import net.minecraft.world.level.chunk.DataLayer;
import net.minecraft.world.level.lighting.LevelLightEngine;

/** Omit unavailable client lighting so unloaded sections cannot be mistaken for darkness. */
final class BlockLightEvidence {
    private BlockLightEvidence() {
    }

    static void append(JsonObject result, LevelReader world, BlockPos pos) {
        int x = SectionPos.blockToSectionCoord(pos.getX());
        int z = SectionPos.blockToSectionCoord(pos.getZ());
        if (world.isOutsideBuildHeight(pos) || !world.hasChunk(x, z)) {
            return;
        }
        LevelLightEngine engine = world.getLightEngine();
        if (!engine.lightOnInColumn(SectionPos.getZeroNode(x, z))) {
            return;
        }
        DataLayer layer = engine.getLayerListener(LightLayer.BLOCK).getDataLayerData(SectionPos.of(pos));
        if (layer != null) {
            result.addProperty("block_light", layer.get(
                SectionPos.sectionRelative(pos.getX()),
                SectionPos.sectionRelative(pos.getY()),
                SectionPos.sectionRelative(pos.getZ())
            ));
        }
    }
}
