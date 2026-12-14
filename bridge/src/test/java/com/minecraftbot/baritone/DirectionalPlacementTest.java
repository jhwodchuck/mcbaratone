package com.minecraftbot.baritone;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import net.minecraft.core.Direction;
import net.minecraft.core.FrontAndTop;
import net.minecraft.core.component.DataComponents;
import net.minecraft.network.chat.Component;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.properties.AttachFace;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

class DirectionalPlacementTest {
    @BeforeAll
    static void bootstrap() {
        net.minecraft.SharedConstants.tryDetectVersion();
        net.minecraft.server.Bootstrap.bootStrap();
    }

    static JsonObject request(String id, String supportFace, String facing) {
        var p = new JsonObject();
        for (String field : new String[]{"block", "expected_item", "expected_placed_block"})
            p.addProperty(field, "minecraft:" + id);
        for (String axis : new String[]{"x", "y", "z"}) p.addProperty(axis, 42);
        p.addProperty("support_face", supportFace);
        p.addProperty("facing", facing);
        return p;
    }

    @Test
    void restrictsRequestBeforeAnyControls() {
        for (var bad : new JsonObject[]{request("stone", "up", "west"),
                request("hopper", "down", "up"), request("hopper", "north", "north"),
                request("piston", "up", "down"), request("stone_button", "up", "north")})
            assertThrows(IllegalArgumentException.class, () -> DirectionalPlacement.parse(bad));
        var p = request("observer", "up", "north");
        p.remove("expected_item");
        assertThrows(IllegalArgumentException.class, () -> DirectionalPlacement.parse(p));
    }

    @Test
    void matchesActualPistonAndObserverStateOnly() {
        var data = new JsonObject();
        var piston = DirectionalPlacement.parse(request("piston", "up", "west"));
        var observer = DirectionalPlacement.parse(request("observer", "up", "west"));
        var state = Blocks.PISTON.defaultBlockState().setValue(BlockStateProperties.FACING, Direction.WEST);
        assertTrue(piston.matches(state, data));
        assertEquals("west", data.get("facing").getAsString());
        assertFalse(piston.matches(state.setValue(BlockStateProperties.FACING, Direction.NORTH), data));
        assertFalse(observer.matches(state, data));
        assertFalse(data.has("facing"));
        assertTrue(observer.matches(Blocks.OBSERVER.defaultBlockState()
            .setValue(BlockStateProperties.FACING, Direction.WEST), data));
    }

    @Test
    void checksCrafterTopAndButtonWall() {
        var data = new JsonObject();
        var crafter = DirectionalPlacement.parse(request("crafter", "up", "north"));
        var state = Blocks.CRAFTER.defaultBlockState();
        assertTrue(crafter.matches(state.setValue(BlockStateProperties.ORIENTATION, FrontAndTop.NORTH_UP), data));
        assertFalse(crafter.matches(state.setValue(BlockStateProperties.ORIENTATION, FrontAndTop.UP_NORTH), data));
        var button = DirectionalPlacement.parse(request("stone_button", "north", "north"));
        var key = Blocks.STONE_BUTTON.defaultBlockState().setValue(BlockStateProperties.HORIZONTAL_FACING, Direction.NORTH);
        assertTrue(button.matches(key.setValue(BlockStateProperties.ATTACH_FACE, AttachFace.WALL), data));
        assertFalse(button.matches(key.setValue(BlockStateProperties.ATTACH_FACE, AttachFace.FLOOR), data));
    }

    @Test
    void hopperOutputMustPointAtSupport() {
        var data = new JsonObject();
        var down = DirectionalPlacement.parse(request("hopper", "up", "down"));
        var side = DirectionalPlacement.parse(request("hopper", "west", "east"));
        var hopper = Blocks.HOPPER.defaultBlockState();
        assertTrue(down.matches(hopper, data));
        assertFalse(side.matches(hopper, data));
        assertTrue(side.matches(hopper.setValue(BlockStateProperties.FACING_HOPPER, Direction.EAST), data));
    }

    @Test
    @SuppressWarnings("unchecked")
    void feedEvidenceRequiresPlainStackableItem() {
        // Offline bootstrap leaves item defaults unbound until data packs load.
        net.minecraft.core.Holder.Reference<net.minecraft.world.item.Item> holder =
            org.mockito.Mockito.mock(net.minecraft.core.Holder.Reference.class);
        org.mockito.Mockito.when(holder.value()).thenReturn(Items.IRON_NUGGET);
        org.mockito.Mockito.when(holder.components()).thenReturn(net.minecraft.core.component.DataComponentMap.builder()
            .set(DataComponents.ITEM_NAME, Component.literal("Test item"))
            .set(DataComponents.MAX_STACK_SIZE, 64).build());
        var stack = new ItemStack(holder);
        stack.setCount(9);
        assertTrue(ItemStackJsonSerializer.serialize(stack, 0).get("plain_for_feed").getAsBoolean());
        stack.set(DataComponents.CUSTOM_NAME, Component.literal("special"));
        for (var excluded : new ItemStack[]{stack, ItemStack.EMPTY, ItemStackJsonSerializerTest.stack(Items.IRON_PICKAXE, 250)})
            assertFalse(ItemStackJsonSerializer.serialize(excluded, 0).get("plain_for_feed").getAsBoolean());
    }
}
