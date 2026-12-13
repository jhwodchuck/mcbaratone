package com.minecraftbot.baritone;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import com.google.gson.JsonObject;
import net.minecraft.core.BlockPos;
import net.minecraft.core.SectionPos;
import net.minecraft.world.level.LevelReader;
import net.minecraft.world.level.LightLayer;
import net.minecraft.world.level.chunk.DataLayer;
import net.minecraft.world.level.lighting.LayerLightEventListener;
import net.minecraft.world.level.lighting.LevelLightEngine;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

class BlockLightEvidenceTest {
    @BeforeAll
    static void initializeMinecraft() {
        net.minecraft.SharedConstants.tryDetectVersion();
        net.minecraft.server.Bootstrap.bootStrap();
    }

    @Test
    void distinguishesMissingLightDataFromMeasuredDarkness() {
        BlockPos pos = new BlockPos(-17, -4, 34);
        LevelReader world = mock(LevelReader.class);
        LevelLightEngine engine = mock(LevelLightEngine.class);
        LayerLightEventListener light = mock(LayerLightEventListener.class);
        when(world.getLightEngine()).thenReturn(engine);
        when(engine.getLayerListener(LightLayer.BLOCK)).thenReturn(light);

        JsonObject result = new JsonObject();
        BlockLightEvidence.append(result, world, pos);
        assertFalse(result.has("block_light"));
        when(world.hasChunk(-2, 2)).thenReturn(true);
        BlockLightEvidence.append(result, world, pos);
        assertFalse(result.has("block_light"));
        when(engine.lightOnInColumn(SectionPos.getZeroNode(-2, 2))).thenReturn(true);
        BlockLightEvidence.append(result, world, pos);
        assertFalse(result.has("block_light"));

        DataLayer data = new DataLayer();
        when(light.getDataLayerData(SectionPos.of(pos))).thenReturn(data);
        BlockLightEvidence.append(result, world, pos);
        assertEquals(0, result.get("block_light").getAsInt());
        data.set(15, 12, 2, 15);
        BlockLightEvidence.append(result, world, pos);
        assertEquals(15, result.get("block_light").getAsInt());

        when(world.isOutsideBuildHeight(pos)).thenReturn(true);
        JsonObject outside = new JsonObject();
        BlockLightEvidence.append(outside, world, pos);
        assertFalse(outside.has("block_light"));
    }
}
