"""Compare the original marquee strip builder 0x46e8b0 with the native recovery."""

import argparse
import ctypes as c
import json
import random
import struct
from pathlib import Path

from original import Original
from oracle_kit import Pool, Resolve, Stubs, build

U = c.c_uint32
Draw = c.CFUNCTYPE(c.c_uint16, c.c_uint16, c.c_void_p)
Allocate = c.CFUNCTYPE(c.c_uint32, c.c_uint32, c.c_void_p)
Range = c.CFUNCTYPE(c.c_int, c.c_uint32, c.POINTER(c.c_uint32), c.POINTER(c.c_uint32), c.c_void_p)
Bind = c.CFUNCTYPE(None, c.c_uint32, c.c_void_p)
Append = c.CFUNCTYPE(None, c.c_uint32, c.c_uint32, c.c_void_p)
SIZE = 0x200


class Services(c.Structure):
    _fields_ = [("resolve", Resolve), ("allocate", Allocate), ("draw", Draw), ("range", Range), ("context", c.c_void_p)]


class Hooks(c.Structure):
    _fields_ = [("bind_frame", Bind), ("append", Append), ("context", c.c_void_p)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--cases", type=int, default=2048)
    args = parser.parse_args()
    n = build(
        args.build_dir,
        "marquee",
        [
            "particle_init.c",
            "call_glue.c",
            "board_burst.c",
            "block_factory.c",
            "board_cells.c",
            "board_markers.c",
            "actor_storage.c",
            "actor_fields.c",
            "board.c",
            "fixed_point.c",
            "board_actions.c",
            "surface.c",
            "render_pixel.c",
            "palette_map.c",
            "palette_tables.c",
            "palette_color.c",
            "render_dispatch.c",
            "render_color.c",
            "render_palette.c",
            "render_weights.c",
            "render_color_bank.c",
            "render_geometry.c",
            "render_row.c",
            "render_rectangle.c",
            "render_preparation.c",
            "image.c",
            "vf.c",
            "random.c",
        ],
    )
    n.vertrix_marquee_build.argtypes = [U, U, U, U, U, c.POINTER(Services), c.POINTER(Hooks)]
    original = Original(args.executable)
    cpu = original.cpu
    rng = random.Random(0x430660)
    pool = Pool(cpu, 9, 0x200)
    # the rings build 54 actors; the pool objects are the actor storage only
    board = pool.handles[0]
    targets = pool.handles[1:]
    draws, allocations, events, native_events = [], [], [], []
    replay = {"draws": [], "allocs": []}

    def handler(address, eax, edx, ebx, ecx, stack):
        if address == 0x4CA000:
            handle = targets[len(allocations) % len(targets)]
            allocations.append(handle)
            return handle
        if address == 0x4826C0:
            draws.append(rng.randrange(edx & 0xFFFF))
            return draws[-1]
        events.append((address, eax, edx))
        return None

    stubs = Stubs(cpu, handler)
    for address in (0x4CA000, 0x4826C0, 0x4AC8A0, 0x4B5E70):
        stubs.add(address)

    @Draw
    def draw(divisor, context):
        value = replay["draws"].pop(0)
        assert value < divisor
        return value

    @Allocate
    def allocate(size, context):
        assert size == 0x15C
        return replay["allocs"].pop(0)

    @Range
    def table_range(index, lo, hi, context):
        return 0

    @Bind
    def bind(actor, context):
        native_events.append((0x4AC8A0, actor, None))

    @Append
    def append(list_address, item, context):
        native_events.append((0x4B5E70, list_address, item))

    services = Services(pool.resolve, allocate, draw, table_range, None)
    hooks = Hooks(bind, append, None)
    totals = {}
    for case in range(args.cases):
        pool.fill(rng)
        draws.clear()
        allocations.clear()
        events.clear()
        native_events.clear()
        owner, a, b, c_ = (rng.randrange(1 << 32) for _ in range(4))
        forward = rng.choice([0, 1, 1, 2, 0xFFFFFFFF])
        original.call(0x46E8B0, eax=owner, edx=a, ebx=b, ecx=c_, args=(forward,))
        replay["allocs"] = list(allocations)
        assert n.vertrix_marquee_build(owner, a, b, c_, forward, c.byref(services), c.byref(hooks)), case
        original_events = [(a_, e, d if a_ == 0x4B5E70 else None) for a_, e, d in events]
        assert original_events == native_events, (case, original_events[:3], native_events[:3])
        assert pool.same(), (case, pool.diff())
        assert not replay["allocs"], case
        key = "forward" if forward == 1 else "backward"
        totals[key] = totals.get(key, 0) + 1
    report = {
        "status": "passed",
        "complete_original_executions": totals,
        "scope": "Complete 46e8b0 executes in the original (operator new 4ca000 and the draw "
        "4826c0 stubbed and replayed; the frame binding 4ac8a0 and the list append "
        "4b5e70 logged); the call log, the board and every object compare.",
    }
    (args.build_dir / "marquee-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
