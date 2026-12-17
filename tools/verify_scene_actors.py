"""Compare the original delay actor 0x471340 and banner actor 0x472620 with the native
recovery."""

import ctypes as c
import struct

from oracle_screen import run_screen

U = c.c_uint32
DELAY = {0x4CA000: 0, 0x4ABD70: 0, 0x4ADF20: 5, 0x4AC8F0: 0, 0x4AC7D0: 0, 0x4B5E70: 0}
BANNER = {
    0x4CA000: 0,
    0x4ABD70: 0,
    0x4ADF20: 5,
    0x4AC8D0: 0,
    0x4AC710: 0,
    0x4AC8A0: 0,
    0x4AC7B0: 0,
    0x4AC8F0: 0,
    0x4B5E70: 0,
}


def registers(rng, pool, cpu):
    values = [rng.getrandbits(32) for _ in range(3)]
    return {"edx": values[0], "ebx": values[1], "ecx": values[2]}, (), tuple(values)


def delay_case(rng, pool, cpu):
    cpu.mem_write(0x532A64, struct.pack("<I", rng.randrange(0, 8)))
    return registers(rng, pool, cpu)


run_screen(
    "delay-actor",
    0x471340,
    ["scene_actors.c"],
    "vertrix_delay_actor_spawn",
    [U, U, U],
    U,
    DELAY,
    delay_case,
    "The original executes completely with its callees stubbed and logged; the delay index "
    "is below eight and the table 0x53bdac holds random dwords. Every call with the "
    "caller registers, the returned eax and every pool object compare.",
    wrappers=(0x4ABD70,),
    globals_ranges=((0x53BDAC, 0x20),),
)
run_screen(
    "banner-actor",
    0x472620,
    ["scene_actors.c"],
    "vertrix_banner_actor_spawn",
    [U, U, U],
    U,
    BANNER,
    registers,
    "The original executes completely with its callees stubbed and logged (0x4adf20 with "
    "its five stack arguments); the frame global 0x532a68 holds random data. Every call, "
    "the returned eax and every pool object compare.",
    wrappers=(0x4ABD70,),
    globals_ranges=((0x532A68, 4),),
)


OVERLAY = {0x4CA000: 0, 0x4B5400: 0, 0x4ADF20: 5, 0x4B54D0: 1}
TABLES = (0x517AF4, 0x517C64)


def overlay_case(rng, pool, cpu):
    values = [rng.getrandbits(32) for _ in range(3)]
    source = rng.choice(pool.handles)
    return ({"eax": source, "edx": values[0], "ebx": values[1], "ecx": values[2]}, (), (source, *values))


def overlay_patch(rng, handle, data):
    data[0x158:0x15C] = rng.choice(TABLES).to_bytes(4, "little")


run_screen(
    "overlay-actor",
    0x472C10,
    ["scene_actors.c"],
    "vertrix_overlay_spawn",
    [U, U, U, U],
    U,
    OVERLAY,
    overlay_case,
    "The original executes completely with its callees stubbed and logged (0x4adf20 with "
    "its five stack arguments, the two virtual calls through the real vtables 0x517af4 and "
    "0x517c64). Every call, the returned eax and every pool object compare.",
    wrappers=(0x4B5400,),
    patch=overlay_patch,
    table_targets=(0x517AF4, 0x517AFC, 0x517C64, 0x517C6C),
)
