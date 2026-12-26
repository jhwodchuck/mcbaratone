"""One open-front market bay next to an existing job site. Never break or move anything."""

import math
from dataclasses import dataclass

from ..common import pearl_shelter as shelter

COBBLE = "minecraft:cobblestone"
TORCH = "minecraft:torch"
STATIONS = {"cleric": "minecraft:brewing_stand", "farmer": "minecraft:composter"}
SOIL = {"minecraft:dirt", "minecraft:grass_block", "minecraft:stone", "minecraft:andesite",
        "minecraft:granite", "minecraft:diorite"}
RIM = {"minecraft:oak_log", "minecraft:birch_log", "minecraft:spruce_log", "minecraft:acacia_log"}
FACES = {(1, 0): "east", (0, 1): "south", (-1, 0): "west", (0, -1): "north"}


@dataclass(frozen=True)
class Bay:
    aisle: tuple
    front: tuple

    def at(self, across, along, height=0):
        # Local aisle (1,1), three-block stone wall along x=0, openings at both ends.
        x, y, z = self.aisle
        dx, dz = self.front
        return x + dx*(across-1) - dz*(along-1), y + height, z + dz*(across-1) + dx*(along-1)

    def roof(self):
        return (self.at(x, z, 3) for x in range(3) for z in range(3))

    def plan(self):
        # (target, required support, support face, stand, item)
        p = self.at
        yield p(0, -1), p(0, -1, -1), "up", p(1, -1), COBBLE
        for h in (0, 1):
            yield p(0, 0, h), p(0, 0, h-1), "up", p(1, 0), COBBLE
        # A raised step puts the eye above the top of the second wall block.
        yield p(0, 0, 2), p(0, 0, 1), "up", p(0, -1, 1), COBBLE
        # Illuminate the step before extending the roof.
        yield p(0, -1, 1), p(0, -1), "up", p(1, -1), TORCH
        dx, dz = self.front
        for z in (1, 2):
            # Stand beyond the new block to see the face above the wall.
            yield p(0, z, 2), p(0, z-1, 2), FACES[-dz, dx], p(1, z+1), COBBLE
        for z in (1, 2):
            for h in (0, 1):
                yield p(0, z, h), p(0, z, h-1), "up", p(1, z), COBBLE
        for z in range(3):
            for x in (1, 2):
                # Keep the tile immediately in front of the job site free.
                stand = p(2, 2) if (x, z) == (2, 1) else p(x, z)
                yield p(x, z, 2), p(x-1, z, 2), FACES[self.front], stand, COBBLE

    def suitable(self, blocks, *, resume):
        planned = {p: item for p, _, _, _, item in self.plan()} if resume else {}
        # Flat, natural surface with a clear approach at each end. Reject even
        # grass, paths, crops, doors or a workstation in the building volume.
        for x in range(3):
            for z in range(-1, 4):
                if blocks.get(self.at(x, z, -1)) not in SOIL:
                    return False
                for y in range(4):
                    p = self.at(x, z, y)
                    if p in blocks and blocks[p] != planned.get(p):
                        return False
        # No new wall flush against an existing entrance or a raised ledge.
        return not any(self.at(x, z, h) in blocks
                       for x, z in [(-1, i) for i in range(-1, 3)] + [(0, -2)]
                       for h in range(2))


class FarmAwning(Bay):
    """A narrow roof over an existing log walk, anchored only on lower natural soil."""

    def rim(self, offset, height=0, *, outside=False):
        return self.at(0 if outside else 1, 1+offset, height)

    def roof(self):
        yield self.rim(2, 3, outside=True)
        for i in range(-1, 3):
            yield self.rim(i, 3)

    def plan(self):
        r = self.rim
        # Stand on the rim to place the post and torch plinth outside the bed.
        for i, top in ((3, 0), (2, 1)):
            for h in range(-1, top+1):
                yield r(i, h, outside=True), r(i, h-1, outside=True), "up", r(i), COBBLE
        post, step = r(2, 2, outside=True), r(3, 1, outside=True)
        yield post, r(2, 1, outside=True), "up", step, COBBLE
        yield step, r(3, 0, outside=True), "up", r(3), TORCH
        yield r(2, 2), post, FACES[self.front], r(2), COBBLE
        dx, dz = self.front
        for i in (1, 0, -1):
            # Finish from the lower verge without walking through the merchant.
            yield r(i, 2), r(i+1, 2), FACES[dz, -dx], r(i, -1, outside=True), COBBLE

    def suitable(self, blocks, *, resume):
        planned = {p: item for p, _, _, _, item in self.plan()} if resume else {}
        for i in range(-1, 4):
            if (blocks.get(self.rim(i, -1)) not in RIM
                    or blocks.get(self.rim(i, -2, outside=True)) not in SOIL):
                return False
            for outside in (False, True):
                for h in range(-int(outside), 4):
                    cell = self.rim(i, h, outside=outside)
                    if cell in blocks and blocks[cell] != planned.get(cell):
                        return False
        # The post must not block a doorway or close off a channel behind it.
        return all(blocks.get(self.at(x, z, h)) in (None, "minecraft:short_grass")
                   for x, z in [(-1, 3), (-1, 4), (0, 5)] for h in range(-1, 2))


def resume_bay(old, station, role):
    cell = shelter._point(old["aisle"])
    front = tuple(old["front"])
    if cell and front in FACES:
        bay = Bay(cell, front)
        if bay.at(3, 1) == station:
            return bay
        if role == "farmer" and bay.at(2, 1) == station:
            return FarmAwning(cell, front)


def nearby(cell, visitor):
    return math.dist((cell[0] + .5, cell[1], cell[2] + .5), visitor) <= 2.5


def choose(blocks, station, visitor):
    x, y, z = station
    bays = [Bay((x - 2*dx, y, z - 2*dz), (dx, dz)) for dx, dz in FACES]
    if blocks.get(station) == STATIONS["farmer"]:
        bays.extend(FarmAwning((x - dx, y, z - dz), (dx, dz)) for dx, dz in FACES)
    options = [b for b in bays if nearby(b.aisle, visitor) and b.suitable(blocks, resume=False)]
    if options:
        return min(options, key=lambda b: math.dist(visitor, b.aisle))


def covered_access(blocks, cell):
    x, y, z = cell
    return (blocks.get((x, y-1, z)) in shelter.SOLID | RIM and cell not in blocks
            and (x, y+1, z) not in blocks
            and any(blocks.get((x, y+h, z)) in shelter.ROOF for h in range(2, 7)))
