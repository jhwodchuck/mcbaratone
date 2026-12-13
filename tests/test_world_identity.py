import gzip
import struct
from types import SimpleNamespace

import pytest

from baritone_client.automator.automator import EndGameAutomator
from baritone_client.world_identity import read_level_dat_seed


def _name(value: str) -> bytes:
    encoded = value.encode("utf-8")
    return struct.pack(">H", len(encoded)) + encoded


def test_read_level_dat_seed_reads_worldgen_settings(tmp_path):
    expected = -782345678901234567
    payload = b"".join(
        (
            b"\x0a" + _name(""),
            b"\x0a" + _name("Data"),
            b"\x0a" + _name("WorldGenSettings"),
            b"\x04" + _name("seed") + struct.pack(">q", expected),
            b"\x00",  # WorldGenSettings
            b"\x00",  # Data
            b"\x00",  # root
        )
    )
    level_dat = tmp_path / "level.dat"
    with gzip.open(level_dat, "wb") as handle:
        handle.write(payload)

    assert read_level_dat_seed(level_dat) == expected


def _write_nbt(path, *tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wb") as handle:
        handle.write(b"\x0a" + _name("") + b"".join(tags) + b"\x00")


def test_read_level_dat_seed_reads_split_world_gen_settings(tmp_path):
    # Minecraft 26.1 moved WorldGenSettings out of level.dat into
    # data/minecraft/world_gen_settings.dat as {data: {seed, ...}, DataVersion}.
    expected = -782345678901234567
    level_dat = tmp_path / "world" / "level.dat"
    _write_nbt(
        level_dat,
        b"\x0a" + _name("Data"),
        b"\x08" + _name("LevelName") + _name("world"),
        b"\x00",
    )
    _write_nbt(
        tmp_path / "world" / "data" / "minecraft" / "world_gen_settings.dat",
        b"\x0a" + _name("data"),
        b"\x04" + _name("seed") + struct.pack(">q", expected),
        b"\x01" + _name("generate_structures") + b"\x01",
        b"\x00",
        b"\x03" + _name("DataVersion") + struct.pack(">i", 4903),
    )

    assert read_level_dat_seed(level_dat) == expected


def test_read_level_dat_seed_without_any_world_gen_settings_is_unknown(tmp_path):
    level_dat = tmp_path / "world" / "level.dat"
    _write_nbt(level_dat, b"\x0a" + _name("Data"), b"\x00")

    assert read_level_dat_seed(level_dat) is None
    assert read_level_dat_seed(tmp_path / "missing" / "level.dat") is None


def test_read_level_dat_seed_skips_corrupt_deflate_data(tmp_path):
    level_dat = tmp_path / "level.dat"
    settings = tmp_path / "data" / "minecraft" / "world_gen_settings.dat"
    damaged = bytearray(gzip.compress(b""))
    damaged[10] = 0x07  # Reserved DEFLATE block type after a valid gzip header.
    level_dat.write_bytes(damaged)
    _write_nbt(
        settings,
        b"\x0a" + _name("data"),
        b"\x04" + _name("seed") + struct.pack(">q", 0),
        b"\x00",
    )
    assert read_level_dat_seed(level_dat) == 0

    settings.write_bytes(damaged)
    assert read_level_dat_seed(level_dat) is None


@pytest.mark.parametrize(
    ("tag", "payload"),
    [
        (b"\x06", struct.pack(">d", 12.75)),
        (b"\x06", struct.pack(">d", float("inf"))),
        (b"\x08", _name("123")),
        (b"\x0a", b"\x00"),
    ],
    ids=["fraction", "infinity", "numeric-string", "compound"],
)
def test_read_level_dat_seed_rejects_non_integer_tags(tmp_path, tag, payload):
    level_dat = tmp_path / "level.dat"
    _write_nbt(level_dat, b"\x0a" + _name("Data"), b"\x00")
    _write_nbt(
        tmp_path / "data" / "minecraft" / "world_gen_settings.dat",
        b"\x0a" + _name("data"),
        tag + _name("seed") + payload,
        b"\x00",
    )
    assert read_level_dat_seed(level_dat) is None


def test_world_seed_override_strengthens_dedicated_server_identity(tmp_path):
    class Transport:
        host = "localhost"
        port = 5610

        def dispatch(self, route, _payload):
            if route == "get_state":
                return {"dimension": "minecraft:overworld"}
            return {}

    client = SimpleNamespace(transport=Transport())
    automator = EndGameAutomator(
        client,
        checkpoint_dir=tmp_path,
        world_seed_override=123456789,
    )

    identity = automator._get_current_world_identity()
    assert identity.seed == 123456789
    assert identity.server_address == "localhost:5610"
    assert identity.strength == "strong"

