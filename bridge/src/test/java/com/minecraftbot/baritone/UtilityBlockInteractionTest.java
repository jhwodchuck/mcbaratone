package com.minecraftbot.baritone;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import net.minecraft.core.Direction;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

class UtilityBlockInteractionTest {
    @Test
    void acceptsOnlyMatchingPlacedVariants() {
        assertTrue(PlaceBlockCommandHandler.placementVariant("minecraft:oak_sign", "minecraft:oak_wall_sign"));
        assertTrue(PlaceBlockCommandHandler.placementVariant("minecraft:birch_hanging_sign", "minecraft:birch_wall_hanging_sign"));
        assertTrue(PlaceBlockCommandHandler.placementVariant("minecraft:sponge", "minecraft:wet_sponge"));
        assertTrue(PlaceBlockCommandHandler.placementVariant("minecraft:redstone_torch", "minecraft:redstone_wall_torch"));
        assertFalse(PlaceBlockCommandHandler.placementVariant("minecraft:oak_sign", "minecraft:birch_wall_sign"));
        assertFalse(PlaceBlockCommandHandler.placementVariant("minecraft:barrel", "minecraft:chest"));
    }

    @Test
    void acceptsOnlyFiniteNormalizedHitCoordinates() {
        assertTrue(InteractBlockCommandHandler.validNormalizedHit(0, 0.5, 1));
        assertFalse(InteractBlockCommandHandler.validNormalizedHit(-0.001, 0.5, 0.5));
        assertFalse(InteractBlockCommandHandler.validNormalizedHit(0.5, 1.001, 0.5));
        assertFalse(InteractBlockCommandHandler.validNormalizedHit(0.5, Double.NaN, 0.5));
        assertFalse(InteractBlockCommandHandler.validNormalizedHit(0.5, 0.5, Double.POSITIVE_INFINITY));
    }

    @Test
    void rejectsMismatchedGuardsAndParsesFacesCaseInsensitively() {
        assertTrue(InteractBlockCommandHandler.matchesGuard("minecraft:the_nether", "minecraft:the_nether"));
        assertFalse(InteractBlockCommandHandler.matchesGuard("minecraft:the_nether", "minecraft:overworld"));
        assertEquals(Direction.NORTH, InteractBlockCommandHandler.parseFace("north"));
        assertThrows(IllegalArgumentException.class, () -> InteractBlockCommandHandler.parseFace("inside"));
        Vec3 endpoint = InteractBlockCommandHandler.explicitHitEndpoint(2, 3, 4, 0.5, 0, 1, Direction.UP);
        assertEquals(2.5, endpoint.x, 1e-9);
        assertEquals(3.9999, endpoint.y, 1e-9);
        assertEquals(4.9999, endpoint.z, 1e-9);
    }
}
