"""Compare the original game screen decor builder 0x46b810 with the native recovery."""

import ctypes as c
import struct

from oracle_screen import run_screen

U = c.c_uint32
CALLEES = {
    0x471100: 2,
    0x4178D0: 0,
    0x4126F0: 0,
    0x4123D0: 0,
    0x4CA000: 0,
    0x4B6350: 0,
    0x4ADF20: 5,
    0x4B65D0: 3,
    0x4B5E70: 0,
}
RANGES = ((0x4F888A, 0x4F8CE0 - 0x4F888A), (0x4FBF28, 0xC0), (0x5466C4, 4), (0x5345D4, 0x50), (0x4F9C07, 4))


def generate(rng, pool, cpu):
    mode = rng.getrandbits(32)
    selector = rng.choice([0xFFFFFFFF, 0xFFFFFFFF, 0x20, 0x21, 0x22, rng.getrandbits(32)])
    cpu.mem_write(0x532A68, struct.pack("<I", rng.randrange(0, 19)))
    cpu.mem_write(0x532A6C, struct.pack("<I", rng.randrange(0, 19)))
    return {"eax": mode, "edx": selector}, (), (mode, selector)


run_screen(
    "hud-builder",
    0x46B810,
    ["hud_builder.c"],
    "vertrix_hud_build",
    [U, U],
    U,
    CALLEES,
    generate,
    "The original executes completely with its callees stubbed and logged (0x471100 as a "
    "stdcall routine with two stack arguments); the layout tables, the frame table and the "
    "name table hold random data, the selected characters are small. The slot test "
    "0x4178d0 answers -1 or 0, the name box test 0x4126f0 one or zero. Every call with its "
    "registers (stale ebx and ecx included), the returned eax and every pool object "
    "compare.",
    globals_ranges=RANGES,
    handle_returns=(0x4B6350,),
    choices={0x4178D0: [0xFFFFFFFF, 0xFFFFFFFF, 0, 5], 0x4126F0: [1, 1, 0]},
)
