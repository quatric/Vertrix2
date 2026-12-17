"""Compare the original options screen builder 0x461fc0 with the native recovery."""

import ctypes as c
import struct

from original import STACK
from oracle_screen import run_screen

U = c.c_uint32
FRAME = STACK - 4
CALLEES = {
    0x4CA070: 0,
    0x4CA280: 0,
    0x4CDFB0: 3,
    0x415ED0: 0,
    0x4CA370: 0,
    0x460A40: 5,
    0x460C50: 11,
    0x460AD0: 5,
    0x4AC4F0: 0,
    0x460ED0: 12,
    0x460FA0: 17,
    0x460B60: 12,
    0x4CA000: 0,
    0x4B5C60: 0,
    0x4ABD70: 0,
    0x4AC8F0: 0,
    0x4AC7B0: 0,
    0x4B5E70: 0,
    0x4CDA10: 0,
}
RANGES = ((0x4F9BF5, 12), (0x4F7B8E, 4), (0x532B98, 0x28), (0x558C7C, 4))
SELECTION = U(0xDEADBEEF)


def string_effect(cpu, rng, eax, edx, ebx, ecx, stack):
    value = rng.getrandbits(32)
    cpu.mem_write(eax, struct.pack("<I", value))
    return value


def generate(rng, pool, cpu):
    cpu.mem_write(0x558C7C, struct.pack("<I", rng.choice(pool.handles)))
    stale = struct.unpack("<H", bytes(cpu.mem_read(FRAME - 0x32, 2)))[0]
    SELECTION.value = 0xDEADBEEF
    cpu.mem_write(0x532A48, struct.pack("<I", 0x1234567))
    return {}, (), (FRAME, stale, c.byref(SELECTION))


def post(cpu, args):
    assert SELECTION.value == struct.unpack("<I", bytes(cpu.mem_read(0x532A48, 4)))[0]


run_screen(
    "options-screen",
    0x461FC0,
    ["options_screen.c"],
    "vertrix_options_build",
    [U, U, c.POINTER(U)],
    U,
    CALLEES,
    generate,
    "The original executes completely with its callees stubbed and logged (0x4cdfb0 as a "
    "cdecl call; 0x4ca280 and 0x4ca370 store a random dword through their local pointer and "
    "the native reads it back); the settings, the glyph dwords and the screen object "
    "hold random data. Every call with its registers and stack arguments (up to 17), the "
    "stored dword 0x532a48 and every pool object compare.",
    globals_ranges=RANGES,
    effects={0x4CA280: string_effect, 0x4CA370: string_effect},
    handle_returns=(0x4B5C60, 0x4ABD70),
    pool_size=0x200,
    post=post,
    compare=False,
)
