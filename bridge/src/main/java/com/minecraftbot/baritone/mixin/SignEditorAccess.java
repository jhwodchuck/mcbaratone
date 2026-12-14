package com.minecraftbot.baritone.mixin;

import net.minecraft.client.gui.screens.inventory.AbstractSignEditScreen;
import net.minecraft.world.level.block.entity.SignBlockEntity;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.gen.Accessor;

/** Access only the draft in the player's current vanilla editor. */
@Mixin(AbstractSignEditScreen.class)
public interface SignEditorAccess {
    @Accessor("sign") SignBlockEntity bridgeSign();
    @Accessor("isFrontText") boolean bridgeFront();
    @Accessor("messages") String[] bridgeDraft();
}
